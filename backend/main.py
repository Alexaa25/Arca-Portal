import sys
import os
import json
import logging
import random
from typing import List, Optional
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "ml"))

from fastapi import FastAPI, Depends, HTTPException, status, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse
from fastapi.security import OAuth2PasswordRequestForm
from pydantic import BaseModel
from sqlalchemy.orm import Session

from database import get_db, init_db, User, Product, Order, OrderLine, Notification, SubstitutionSurvey
from auth import hash_password, verify_password, create_access_token, get_current_user, require_operator
from services.similarity import find_substitutes, best_substitute
from services.tuali import send_substitution_alert, send_order_status_update, award_loyalty_points
from services.sap import submit_order_to_sap, notify_cedis_transport
from ml.predictor import predict_substitution_probability

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

SUBSTITUTION_THRESHOLD = 0.22   # probability above which we flag a line for substitution survey
SURVEY_TIMEOUT_MINUTES = 30     # minutes client has to respond before auto-select
LOYALTY_POINTS_PER_SUBSTITUTION = 50
# Products offered as alternatives must have LOW historical substitution rate.
# 25% (BU baseline) is still acceptable as an alternative; 45%+ (real history) is not.
CANDIDATE_EXCLUSION_THRESHOLD = 0.45


def _safe_candidates(products: list) -> list:
    """Return only products suitable to be offered as substitutes:
    in-stock AND without a strong historical substitution record."""
    result = []
    for p in products:
        if p.get("stock", 0) <= 0:
            continue
        prob = predict_substitution_probability(
            sku=p["sku"], cedis="3804", pais="México",
            business_unit=p.get("business_unit", 1), quantity=1
        )
        if prob < CANDIDATE_EXCLUSION_THRESHOLD:
            result.append(p)
    return result

app = FastAPI(title="Arca Continental Portal", version="1.0.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# WebSocket connection manager for real-time order updates
class ConnectionManager:
    def __init__(self):
        self.active: dict = {}  # order_id → list of websockets

    async def connect(self, ws: WebSocket, order_id: int):
        await ws.accept()
        self.active.setdefault(order_id, []).append(ws)

    def disconnect(self, ws: WebSocket, order_id: int):
        if order_id in self.active:
            self.active[order_id] = [c for c in self.active[order_id] if c != ws]

    async def broadcast_order(self, order_id: int, data: dict):
        for ws in self.active.get(order_id, []):
            try:
                await ws.send_json(data)
            except Exception:
                pass

manager = ConnectionManager()


# ─── Pydantic schemas ────────────────────────────────────────────────────────

class UserRegisterRequest(BaseModel):
    email: str
    name: str
    password: str
    role: str = "client"
    cedis: Optional[str] = None

class UserResponse(BaseModel):
    id: int
    email: str
    name: str
    role: str
    loyalty_points: int
    cedis: Optional[str]

class TokenResponse(BaseModel):
    access_token: str
    token_type: str
    user: UserResponse

class OrderLineRequest(BaseModel):
    sku: str
    product_name: str
    quantity: int
    unit_price: float = 0.0

class OrderRequest(BaseModel):
    cedis: str
    country: str = "México"
    lines: List[OrderLineRequest]

class OrderStatusUpdate(BaseModel):
    status: str

class SurveyAnswerRequest(BaseModel):
    selected_sku: str
    selected_name: str

class ProductResponse(BaseModel):
    id: int
    sku: str
    name: str
    category: Optional[str]
    price: float
    stock: int
    business_unit: int


# ─── Startup ─────────────────────────────────────────────────────────────────

@app.on_event("startup")
def startup():
    init_db()
    _seed_demo_users()
    _seed_demo_orders()
    _refresh_pending_survey_options()

def _seed_demo_users():
    db = next(get_db())
    try:
        if db.query(User).count() == 0:
            demo_users = [
                User(email="cliente@demo.com", name="Maria Garcia", password_hash=hash_password("demo123"),
                     role="client", loyalty_points=0),
                User(email="operador@demo.com", name="Carlos Lopez", password_hash=hash_password("demo123"),
                     role="operator", cedis="3804"),
                User(email="admin@demo.com", name="Admin Arca", password_hash=hash_password("admin123"),
                     role="admin", cedis="3804"),
            ]
            db.add_all(demo_users)
            db.commit()
            logger.info("Demo users created")
    finally:
        db.close()


def _refresh_pending_survey_options():
    """Regenerate survey options for all pending surveys using the latest similarity logic."""
    db = next(get_db())
    try:
        pending = db.query(SubstitutionSurvey).filter(SubstitutionSurvey.status == "pending").all()
        if not pending:
            return
        all_products = db.query(Product).all()
        raw = [{"sku": p.sku, "name": p.name, "price": p.price, "stock": p.stock, "business_unit": getattr(p, "business_unit", 1)} for p in all_products]
        candidates = _safe_candidates(raw)
        for survey in pending:
            line = db.query(OrderLine).filter(OrderLine.id == survey.order_line_id).first()
            if not line:
                continue
            alternatives = find_substitutes(
                line.sku, line.product_name, candidates, top_n=4,
                original_price=line.unit_price
            )
            survey.options = json.dumps(alternatives, ensure_ascii=False)
        db.commit()
        logger.info(f"Refreshed options for {len(pending)} pending surveys")
    except Exception as e:
        logger.error(f"Failed to refresh survey options: {e}")
        db.rollback()
    finally:
        db.close()


def _seed_demo_orders():
    """Create demo orders with substitution alerts so the system looks alive on first run."""
    db = next(get_db())
    try:
        # Skip if substitution surveys already exist (means demo orders were already created)
        if db.query(SubstitutionSurvey).count() > 0:
            return

        client = db.query(User).filter(User.role == "client").first()
        if not client:
            return

        products = db.query(Product).all()
        if not products:
            return

        raw_candidates = [{"sku": p.sku, "name": p.name, "price": p.price, "stock": p.stock, "business_unit": getattr(p, "business_unit", 1)} for p in products]
        all_candidates = _safe_candidates(raw_candidates)

        high_risk = []
        low_risk = []
        for p in products:
            prob = predict_substitution_probability(p.sku, "3804", "México", p.business_unit, 10)
            if prob >= SUBSTITUTION_THRESHOLD and len(high_risk) < 12:
                high_risk.append((p, prob))
            elif prob < SUBSTITUTION_THRESHOLD and len(low_risk) < 9:
                low_risk.append((p, prob))

        if len(high_risk) < 3:
            logger.warning("Not enough high-risk products to seed demo orders")
            return

        demo_configs = [
            {"cedis": "3804", "country": "México",   "lines": high_risk[0:3] + low_risk[0:2]},
            {"cedis": "3001", "country": "México",   "lines": high_risk[3:5] + low_risk[2:4]},
            {"cedis": "71",   "country": "Ecuador",  "lines": high_risk[5:7] + low_risk[4:5]},
        ]

        operators = db.query(User).filter(User.role.in_(["operator", "admin"])).all()

        for cfg in demo_configs:
            lines_data = cfg["lines"]
            if not lines_data:
                continue
            subtotal = round(sum(p.price * 10 for p, _ in lines_data), 2)

            order = Order(
                customer_id=client.id,
                cedis=cfg["cedis"],
                status="Registrado",
                subtotal=subtotal,
                total=round(subtotal * 1.16, 2),
                country=cfg["country"],
                sap_order_id=f"SAP-D{random.randint(10000, 99999)}"
            )
            db.add(order)
            db.flush()

            risk_count = 0
            for p, prob in lines_data:
                needs_sub = prob >= SUBSTITUTION_THRESHOLD
                if needs_sub:
                    risk_count += 1
                expires = datetime.utcnow() + timedelta(minutes=SURVEY_TIMEOUT_MINUTES) if needs_sub else None

                ol = OrderLine(
                    order_id=order.id,
                    sku=p.sku,
                    product_name=p.name,
                    quantity=10,
                    unit_price=p.price,
                    status="Registrado",
                    substitution_probability=prob,
                    needs_substitution=needs_sub,
                    survey_expires_at=expires
                )
                db.add(ol)
                db.flush()

                if needs_sub:
                    alternatives = find_substitutes(p.sku, p.name, all_candidates, top_n=4)
                    db.add(SubstitutionSurvey(
                        order_line_id=ol.id,
                        options=json.dumps(alternatives, ensure_ascii=False),
                        expires_at=expires,
                        status="pending"
                    ))
                    db.add(Notification(
                        user_id=client.id,
                        order_id=order.id,
                        order_line_id=ol.id,
                        type="substitution_alert",
                        message=f"El producto '{p.name}' podría no estar disponible ({prob:.0%} de riesgo de sustitución). Por favor elige una alternativa."
                    ))

            for op in operators:
                db.add(Notification(
                    user_id=op.id,
                    order_id=order.id,
                    type="order_update",
                    message=f"Nuevo pedido #{order.id} de {client.name} — CEDIS {cfg['cedis']}."
                            + (f" {risk_count} línea(s) con riesgo de sustitución." if risk_count else "")
                ))

        db.commit()
        logger.info("Demo orders with substitution alerts seeded successfully")
    except Exception as e:
        logger.error(f"Failed to seed demo orders: {e}")
        db.rollback()
    finally:
        db.close()


# ─── Auth ─────────────────────────────────────────────────────────────────────

@app.post("/api/auth/login", response_model=TokenResponse)
def login(form: OAuth2PasswordRequestForm = Depends(), db: Session = Depends(get_db)):
    user = db.query(User).filter(User.email == form.username).first()
    if not user or not verify_password(form.password, user.password_hash):
        raise HTTPException(status_code=401, detail="Email o contraseña incorrectos")
    token = create_access_token({"sub": str(user.id), "role": user.role})
    return {
        "access_token": token,
        "token_type": "bearer",
        "user": {
            "id": user.id, "email": user.email, "name": user.name,
            "role": user.role, "loyalty_points": user.loyalty_points, "cedis": user.cedis
        }
    }

@app.post("/api/auth/register", response_model=TokenResponse)
def register(req: UserRegisterRequest, db: Session = Depends(get_db)):
    if db.query(User).filter(User.email == req.email).first():
        raise HTTPException(status_code=400, detail="Este email ya está registrado")
    user = User(
        email=req.email, name=req.name,
        password_hash=hash_password(req.password),
        role=req.role, cedis=req.cedis
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    token = create_access_token({"sub": str(user.id), "role": user.role})
    return {
        "access_token": token, "token_type": "bearer",
        "user": {
            "id": user.id, "email": user.email, "name": user.name,
            "role": user.role, "loyalty_points": user.loyalty_points, "cedis": user.cedis
        }
    }

@app.get("/api/auth/me", response_model=UserResponse)
def me(current_user: User = Depends(get_current_user)):
    return {
        "id": current_user.id, "email": current_user.email, "name": current_user.name,
        "role": current_user.role, "loyalty_points": current_user.loyalty_points,
        "cedis": current_user.cedis
    }


# ─── Products ─────────────────────────────────────────────────────────────────

@app.get("/api/products", response_model=List[ProductResponse])
def list_products(
    search: Optional[str] = None,
    category: Optional[str] = None,
    db: Session = Depends(get_db),
    _: User = Depends(get_current_user)
):
    query = db.query(Product)
    if search:
        query = query.filter(Product.name.ilike(f"%{search}%"))
    if category:
        query = query.filter(Product.category == category)
    return [
        {"id": p.id, "sku": p.sku, "name": p.name, "category": p.category,
         "price": p.price, "stock": p.stock, "business_unit": p.business_unit}
        for p in query.limit(100).all()
    ]

@app.get("/api/products/categories")
def get_categories(db: Session = Depends(get_db), _: User = Depends(get_current_user)):
    cats = db.query(Product.category).distinct().all()
    return [c[0] for c in cats if c[0]]


# ─── Orders ───────────────────────────────────────────────────────────────────

@app.post("/api/orders")
def create_order(req: OrderRequest, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    if current_user.role not in ("client", "admin"):
        raise HTTPException(status_code=403, detail="Solo los clientes pueden crear pedidos")

    # Create order
    subtotal = sum(l.quantity * l.unit_price for l in req.lines)
    order = Order(
        customer_id=current_user.id,
        cedis=req.cedis,
        status="Registrado",
        subtotal=subtotal,
        total=round(subtotal * 1.16, 2),
        country=req.country,
    )
    db.add(order)
    db.flush()

    lines_for_sap = []
    needs_substitution_lines = []

    for l in req.lines:
        prob = predict_substitution_probability(
            sku=l.sku, cedis=req.cedis, pais=req.country,
            business_unit=1, quantity=l.quantity
        )
        needs_sub = prob >= SUBSTITUTION_THRESHOLD

        ol = OrderLine(
            order_id=order.id,
            sku=l.sku,
            product_name=l.product_name,
            quantity=l.quantity,
            unit_price=l.unit_price,
            status="Registrado",
            substitution_probability=prob,
            needs_substitution=needs_sub,
            survey_expires_at=datetime.utcnow() + timedelta(minutes=SURVEY_TIMEOUT_MINUTES) if needs_sub else None
        )
        db.add(ol)
        db.flush()

        lines_for_sap.append({"sku": l.sku, "name": l.product_name, "quantity": l.quantity})

        if needs_sub:
            needs_substitution_lines.append(ol)

    db.commit()
    db.refresh(order)

    # Submit to SAP
    sap_result = submit_order_to_sap(
        order_id=order.id,
        customer_id=str(current_user.id),
        cedis=req.cedis,
        lines=lines_for_sap
    )
    order.sap_order_id = sap_result["sap_order_id"]
    db.commit()

    # Handle substitution alerts
    all_products = db.query(Product).all()
    raw_prods = [{"sku": p.sku, "name": p.name, "price": p.price, "stock": p.stock, "business_unit": getattr(p, "business_unit", 1)} for p in all_products]
    candidates = _safe_candidates(raw_prods)

    for ol in needs_substitution_lines:
        # Find substitutes (only low-risk products)
        alternatives = find_substitutes(ol.sku, ol.product_name, candidates, top_n=4, original_price=ol.unit_price)
        alts_json = json.dumps(alternatives, ensure_ascii=False)

        # Save survey
        survey = SubstitutionSurvey(
            order_line_id=ol.id,
            options=alts_json,
            expires_at=ol.survey_expires_at,
            status="pending"
        )
        db.add(survey)

        # Notify client
        notif = Notification(
            user_id=current_user.id,
            order_id=order.id,
            order_line_id=ol.id,
            type="substitution_alert",
            message=f"El producto '{ol.product_name}' podría no estar disponible (probabilidad de sustitución: {ol.substitution_probability:.0%}). Por favor elige una alternativa."
        )
        db.add(notif)

        # Tuali notification
        if current_user.tuali_id:
            send_substitution_alert(
                tuali_user_id=current_user.tuali_id,
                order_id=order.id,
                original_product=ol.product_name,
                alternatives=alternatives,
                survey_url=f"http://localhost:8000/survey/{ol.id}"
            )

    # Notify operators
    operators = db.query(User).filter(User.role.in_(["operator", "admin"])).all()
    for op in operators:
        if op.cedis == req.cedis or op.role == "admin":
            op_notif = Notification(
                user_id=op.id,
                order_id=order.id,
                type="order_update",
                message=f"Nuevo pedido #{order.id} de {current_user.name} para CEDIS {req.cedis}."
                        + (f" {len(needs_substitution_lines)} línea(s) con riesgo de sustitución." if needs_substitution_lines else "")
            )
            db.add(op_notif)

    db.commit()

    return {
        "id": order.id,
        "status": order.status,
        "sap_order_id": order.sap_order_id,
        "total": order.total,
        "lines_at_risk": len(needs_substitution_lines),
        "message": "Pedido registrado exitosamente"
    }


@app.get("/api/orders")
def list_orders(db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    if current_user.role in ("operator", "admin"):
        orders = db.query(Order).order_by(Order.created_at.desc()).limit(200).all()
    else:
        orders = db.query(Order).filter(Order.customer_id == current_user.id).order_by(Order.created_at.desc()).all()

    result = []
    for o in orders:
        customer = db.query(User).filter(User.id == o.customer_id).first()
        result.append({
            "id": o.id,
            "customer_name": customer.name if customer else "—",
            "customer_email": customer.email if customer else "—",
            "cedis": o.cedis,
            "status": o.status,
            "total": o.total,
            "sap_order_id": o.sap_order_id,
            "country": o.country,
            "created_at": o.created_at.isoformat(),
            "lines_count": len(o.lines),
            "lines_at_risk": sum(1 for l in o.lines if l.needs_substitution)
        })
    return result


@app.get("/api/orders/{order_id}")
def get_order(order_id: int, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    order = db.query(Order).filter(Order.id == order_id).first()
    if not order:
        raise HTTPException(status_code=404, detail="Pedido no encontrado")
    if current_user.role == "client" and order.customer_id != current_user.id:
        raise HTTPException(status_code=403)

    customer = db.query(User).filter(User.id == order.customer_id).first()
    lines = []
    for l in order.lines:
        survey = db.query(SubstitutionSurvey).filter(SubstitutionSurvey.order_line_id == l.id).first()
        lines.append({
            "id": l.id,
            "sku": l.sku,
            "product_name": l.product_name,
            "quantity": l.quantity,
            "unit_price": l.unit_price,
            "status": l.status,
            "substitution_probability": l.substitution_probability,
            "needs_substitution": l.needs_substitution,
            "substitute_sku": l.substitute_sku,
            "substitute_name": l.substitute_name,
            "survey_status": l.survey_status,
            "survey_expires_at": l.survey_expires_at.isoformat() if l.survey_expires_at else None,
            "survey_options": json.loads(survey.options) if survey else [],
            "survey_id": survey.id if survey else None
        })

    return {
        "id": order.id,
        "customer_name": customer.name if customer else "—",
        "customer_email": customer.email if customer else "—",
        "cedis": order.cedis,
        "status": order.status,
        "subtotal": order.subtotal,
        "total": order.total,
        "sap_order_id": order.sap_order_id,
        "country": order.country,
        "created_at": order.created_at.isoformat(),
        "lines": lines
    }


@app.put("/api/orders/{order_id}/status")
async def update_order_status(
    order_id: int,
    req: OrderStatusUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_operator)
):
    order = db.query(Order).filter(Order.id == order_id).first()
    if not order:
        raise HTTPException(status_code=404, detail="Pedido no encontrado")

    order.status = req.status
    order.operator_id = current_user.id
    db.commit()

    # Notify client
    customer = db.query(User).filter(User.id == order.customer_id).first()
    if customer:
        notif = Notification(
            user_id=customer.id,
            order_id=order.id,
            type="order_update",
            message=f"Tu pedido #{order.id} ahora está: {req.status}"
        )
        db.add(notif)
        db.commit()

        if customer.tuali_id:
            send_order_status_update(customer.tuali_id, order.id, req.status)

    await manager.broadcast_order(order_id, {"order_id": order_id, "status": req.status})
    return {"status": req.status, "message": "Estado actualizado"}


@app.post("/api/orders/{order_id}/acknowledge")
async def acknowledge_substitution(
    order_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_operator)
):
    """Operator acknowledges substitute choice → trigger transport order."""
    order = db.query(Order).filter(Order.id == order_id).first()
    if not order:
        raise HTTPException(status_code=404, detail="Pedido no encontrado")

    sub_lines = [l for l in order.lines if l.needs_substitution]
    transport_lines = []
    for l in order.lines:
        transport_lines.append({
            "sku": l.substitute_sku or l.sku,
            "name": l.substitute_name or l.product_name,
            "quantity": l.quantity
        })

    result = notify_cedis_transport(
        cedis=order.cedis,
        sap_order_id=order.sap_order_id or str(order.id),
        lines=transport_lines
    )

    order.status = "En preparación"
    db.commit()

    customer = db.query(User).filter(User.id == order.customer_id).first()
    if customer:
        notif = Notification(
            user_id=customer.id,
            order_id=order.id,
            type="order_update",
            message=f"Tu pedido #{order.id} está siendo preparado en CEDIS {order.cedis}."
        )
        db.add(notif)
        db.commit()

    await manager.broadcast_order(order_id, {"order_id": order_id, "status": "En preparación"})
    return {"message": "Orden de transporte enviada al CEDIS", "transport": result}


# ─── Substitution Survey ───────────────────────────────────────────────────────

@app.post("/api/survey/{survey_id}/answer")
async def answer_survey(
    survey_id: int,
    req: SurveyAnswerRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    survey = db.query(SubstitutionSurvey).filter(SubstitutionSurvey.id == survey_id).first()
    if not survey:
        raise HTTPException(status_code=404, detail="Encuesta no encontrada")
    if survey.status != "pending":
        raise HTTPException(status_code=400, detail="Esta encuesta ya fue respondida")

    now = datetime.utcnow()
    if survey.expires_at < now:
        survey.status = "expired"
        db.commit()
        raise HTTPException(status_code=400, detail="La encuesta ha expirado")

    survey.selected_sku = req.selected_sku
    survey.selected_name = req.selected_name
    survey.status = "answered"

    # Update order line
    line = db.query(OrderLine).filter(OrderLine.id == survey.order_line_id).first()
    if line:
        line.substitute_sku = req.selected_sku
        line.substitute_name = req.selected_name
        line.survey_status = "answered"

        order = db.query(Order).filter(Order.id == line.order_id).first()
        if order:
            # Notify operators
            operators = db.query(User).filter(User.role.in_(["operator", "admin"])).all()
            for op in operators:
                notif = Notification(
                    user_id=op.id,
                    order_id=order.id,
                    order_line_id=line.id,
                    type="substitution_confirmed",
                    message=f"Pedido #{order.id}: el cliente eligió '{req.selected_name}' como sustituto de '{line.product_name}'. Pendiente de confirmar para envío."
                )
                db.add(notif)

            await manager.broadcast_order(order.id, {
                "order_id": order.id,
                "event": "substitution_answered",
                "line_id": line.id,
                "substitute": req.selected_name
            })

    db.commit()
    return {"message": "Sustituto seleccionado exitosamente", "selected": req.selected_name}


@app.post("/api/orders/{order_id}/re-evaluate")
async def re_evaluate_order(
    order_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_operator)
):
    """Re-run ML risk evaluation on an existing order and create missing surveys."""
    order = db.query(Order).filter(Order.id == order_id).first()
    if not order:
        raise HTTPException(status_code=404, detail="Pedido no encontrado")

    all_products = db.query(Product).all()
    raw_prods = [{"sku": p.sku, "name": p.name, "price": p.price, "stock": p.stock, "business_unit": getattr(p, "business_unit", 1)} for p in all_products]
    candidates = _safe_candidates(raw_prods)

    newly_flagged = 0
    for line in order.lines:
        if line.needs_substitution:
            continue  # already flagged, skip
        prob = predict_substitution_probability(
            sku=line.sku, cedis=order.cedis, pais=order.country,
            business_unit=1, quantity=line.quantity
        )
        if prob < SUBSTITUTION_THRESHOLD:
            continue

        # Flag this line
        line.needs_substitution = True
        line.substitution_probability = prob
        line.survey_status = "pending"
        expires = datetime.utcnow() + timedelta(minutes=SURVEY_TIMEOUT_MINUTES)
        line.survey_expires_at = expires
        db.flush()

        alternatives = find_substitutes(line.sku, line.product_name, candidates, top_n=4, original_price=line.unit_price)
        db.add(SubstitutionSurvey(
            order_line_id=line.id,
            options=json.dumps(alternatives, ensure_ascii=False),
            expires_at=expires,
            status="pending"
        ))

        # Notify the order's customer
        db.add(Notification(
            user_id=order.customer_id,
            order_id=order.id,
            order_line_id=line.id,
            type="substitution_alert",
            message=f"El producto '{line.product_name}' podría no estar disponible ({prob:.0%} riesgo). Por favor elige una alternativa."
        ))
        newly_flagged += 1

    db.commit()
    await manager.broadcast_order(order_id, {"order_id": order_id, "event": "re_evaluated"})
    return {"newly_flagged": newly_flagged, "message": f"{newly_flagged} línea(s) marcadas con riesgo de sustitución."}


@app.post("/api/orders/{order_id}/auto-select-pending")
async def auto_select_pending(
    order_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_operator)
):
    """Operator manually triggers auto-selection for all pending surveys on an order."""
    order = db.query(Order).filter(Order.id == order_id).first()
    if not order:
        raise HTTPException(status_code=404, detail="Pedido no encontrado")

    pending_lines = [
        l for l in order.lines
        if l.needs_substitution and l.survey_status == "pending"
    ]
    if not pending_lines:
        raise HTTPException(status_code=400, detail="No hay encuestas pendientes en este pedido")

    assigned = []
    for line in pending_lines:
        survey = db.query(SubstitutionSurvey).filter(
            SubstitutionSurvey.order_line_id == line.id,
            SubstitutionSurvey.status == "pending"
        ).first()
        if not survey:
            continue
        options = json.loads(survey.options)
        if not options:
            continue
        best = options[0]
        survey.selected_sku = best["sku"]
        survey.selected_name = best["name"]
        survey.status = "auto_selected"
        line.substitute_sku = best["sku"]
        line.substitute_name = best["name"]
        line.survey_status = "auto"
        assigned.append(best["name"])

    if not assigned:
        raise HTTPException(status_code=400, detail="Sin alternativas disponibles")

    # Notify operators
    operators = db.query(User).filter(User.role.in_(["operator", "admin"])).all()
    for op in operators:
        db.add(Notification(
            user_id=op.id,
            order_id=order.id,
            type="substitution_confirmed",
            message=f"Pedido #{order.id}: {len(assigned)} sustituto(s) asignados automáticamente por operador."
        ))
    db.commit()

    await manager.broadcast_order(order_id, {"order_id": order_id, "event": "auto_selected"})
    return {"assigned": len(assigned), "substitutes": assigned}


@app.get("/api/survey/{survey_id}")
def get_survey(survey_id: int, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    survey = db.query(SubstitutionSurvey).filter(SubstitutionSurvey.id == survey_id).first()
    if not survey:
        raise HTTPException(status_code=404, detail="Encuesta no encontrada")
    line = db.query(OrderLine).filter(OrderLine.id == survey.order_line_id).first()
    return {
        "id": survey.id,
        "order_line_id": survey.order_line_id,
        "original_product_name": line.product_name if line else "Producto",
        "original_price": line.unit_price if line else 0.0,
        "options": json.loads(survey.options),
        "status": survey.status,
        "expires_at": survey.expires_at.isoformat(),
        "selected_sku": survey.selected_sku,
        "selected_name": survey.selected_name
    }


# ─── Notifications ────────────────────────────────────────────────────────────

@app.get("/api/notifications")
def list_notifications(db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    notifs = (
        db.query(Notification)
        .filter(Notification.user_id == current_user.id)
        .order_by(Notification.created_at.desc())
        .limit(50)
        .all()
    )
    return [
        {
            "id": n.id, "order_id": n.order_id, "order_line_id": n.order_line_id,
            "type": n.type, "message": n.message, "read": n.read,
            "created_at": n.created_at.isoformat()
        }
        for n in notifs
    ]

@app.put("/api/notifications/{notif_id}/read")
def mark_read(notif_id: int, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    notif = db.query(Notification).filter(
        Notification.id == notif_id, Notification.user_id == current_user.id
    ).first()
    if notif:
        notif.read = True
        db.commit()
    return {"ok": True}

@app.put("/api/notifications/read-all")
def mark_all_read(db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    db.query(Notification).filter(Notification.user_id == current_user.id).update({"read": True})
    db.commit()
    return {"ok": True}


# ─── Metrics (operator/admin) ─────────────────────────────────────────────────

@app.get("/api/metrics")
def get_metrics(db: Session = Depends(get_db), current_user: User = Depends(require_operator)):
    total_orders = db.query(Order).count()
    delivered = db.query(Order).filter(Order.status == "Entregado").count()
    in_transit = db.query(Order).filter(Order.status == "En camino").count()
    registered = db.query(Order).filter(Order.status == "Registrado").count()
    at_risk = db.query(OrderLine).filter(OrderLine.needs_substitution == True).count()
    substituted = db.query(OrderLine).filter(OrderLine.substitute_sku != None).count()

    # Orders by CEDIS
    from sqlalchemy import func
    cedis_counts = db.query(Order.cedis, func.count(Order.id)).group_by(Order.cedis).order_by(func.count(Order.id).desc()).limit(10).all()

    # Recent alerts (unread substitution notifications for operators)
    alerts = (
        db.query(Notification)
        .filter(Notification.user_id == current_user.id, Notification.read == False)
        .order_by(Notification.created_at.desc())
        .limit(20)
        .all()
    )

    return {
        "total_orders": total_orders,
        "delivered": delivered,
        "in_transit": in_transit,
        "registered": registered,
        "at_risk_lines": at_risk,
        "substituted_lines": substituted,
        "substitution_rate": round(substituted / max(at_risk, 1) * 100, 1),
        "top_cedis": [{"cedis": c, "count": n} for c, n in cedis_counts],
        "unread_alerts": len(alerts),
        "alerts": [
            {"id": a.id, "message": a.message, "order_id": a.order_id, "created_at": a.created_at.isoformat()}
            for a in alerts
        ]
    }


# ─── Loyalty Points ───────────────────────────────────────────────────────────

@app.post("/api/orders/{order_id}/award-points")
def award_points(
    order_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_operator)
):
    order = db.query(Order).filter(Order.id == order_id).first()
    if not order:
        raise HTTPException(status_code=404, detail="Pedido no encontrado")

    customer = db.query(User).filter(User.id == order.customer_id).first()
    if not customer:
        raise HTTPException(status_code=404, detail="Cliente no encontrado")

    substituted_lines = [l for l in order.lines if l.substitute_sku]
    if not substituted_lines:
        raise HTTPException(status_code=400, detail="Este pedido no tiene sustituciones")

    points = len(substituted_lines) * LOYALTY_POINTS_PER_SUBSTITUTION
    customer.loyalty_points += points
    db.commit()

    # Send to Tuali
    tuali_result = None
    if customer.tuali_id:
        tuali_result = award_loyalty_points(
            tuali_user_id=customer.tuali_id,
            points=points,
            reason=f"Pedido #{order_id}: {len(substituted_lines)} producto(s) sustituido(s)",
            order_id=order_id
        )

    notif = Notification(
        user_id=customer.id,
        order_id=order.id,
        type="points_awarded",
        message=f"¡Recibiste {points} puntos Tuali por las sustituciones en tu pedido #{order_id}! "
                f"Total acumulado: {customer.loyalty_points} puntos."
    )
    db.add(notif)
    db.commit()

    return {"points_awarded": points, "total_points": customer.loyalty_points, "tuali": tuali_result}


# ─── WebSocket ────────────────────────────────────────────────────────────────

@app.websocket("/ws/orders/{order_id}")
async def websocket_order(ws: WebSocket, order_id: int):
    await manager.connect(ws, order_id)
    try:
        while True:
            await ws.receive_text()
    except WebSocketDisconnect:
        manager.disconnect(ws, order_id)


# ─── Static frontend ──────────────────────────────────────────────────────────

FRONTEND_DIR = Path(__file__).parent.parent / "frontend"
if FRONTEND_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(FRONTEND_DIR)), name="static")

@app.get("/")
def serve_index():
    return FileResponse(str(FRONTEND_DIR / "index.html"))

@app.get("/dashboard")
def serve_dashboard():
    return FileResponse(str(FRONTEND_DIR / "dashboard.html"))

@app.get("/operator")
def serve_operator():
    return FileResponse(str(FRONTEND_DIR / "operator.html"))

@app.get("/survey/{survey_id}")
def serve_survey(survey_id: int):
    return FileResponse(str(FRONTEND_DIR / "survey.html"))
