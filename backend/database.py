from sqlalchemy import create_engine, Column, Integer, String, Float, DateTime, Boolean, ForeignKey, Text
from sqlalchemy.ext.declarative import declarative_base
from sqlalchemy.orm import sessionmaker, relationship
from datetime import datetime

DATABASE_URL = "sqlite:///./arca_portal.db"

engine = create_engine(DATABASE_URL, connect_args={"check_same_thread": False})
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
Base = declarative_base()


class User(Base):
    __tablename__ = "users"
    id = Column(Integer, primary_key=True, index=True)
    email = Column(String, unique=True, index=True, nullable=False)
    name = Column(String, nullable=False)
    password_hash = Column(String, nullable=False)
    role = Column(String, nullable=False)  # "client" | "operator" | "admin"
    customer_id = Column(String, nullable=True)
    tuali_id = Column(String, nullable=True)
    loyalty_points = Column(Integer, default=0)
    cedis = Column(String, nullable=True)  # for operators
    created_at = Column(DateTime, default=datetime.utcnow)
    orders = relationship("Order", back_populates="customer")
    notifications = relationship("Notification", back_populates="user")


class Product(Base):
    __tablename__ = "products"
    id = Column(Integer, primary_key=True, index=True)
    sku = Column(String, index=True, nullable=False)
    name = Column(String, nullable=False)
    business_unit = Column(Integer, default=1)
    category = Column(String, nullable=True)
    price = Column(Float, default=0.0)
    stock = Column(Integer, default=100)
    image_url = Column(String, nullable=True)


class Order(Base):
    __tablename__ = "orders"
    id = Column(Integer, primary_key=True, index=True)
    customer_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    cedis = Column(String, nullable=True)
    status = Column(String, default="Registrado")  # Registrado | En preparación | En camino | Entregado
    subtotal = Column(Float, default=0.0)
    total = Column(Float, default=0.0)
    country = Column(String, default="México")
    business_unit = Column(String, default="Bebidas")
    sap_order_id = Column(String, nullable=True)
    operator_id = Column(Integer, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    customer = relationship("User", back_populates="orders")
    lines = relationship("OrderLine", back_populates="order")
    notifications = relationship("Notification", back_populates="order")


class OrderLine(Base):
    __tablename__ = "order_lines"
    id = Column(Integer, primary_key=True, index=True)
    order_id = Column(Integer, ForeignKey("orders.id"), nullable=False)
    sku = Column(String, nullable=False)
    product_name = Column(String, nullable=False)
    quantity = Column(Integer, default=1)
    unit_price = Column(Float, default=0.0)
    status = Column(String, default="Registrado")
    substitution_probability = Column(Float, nullable=True)
    needs_substitution = Column(Boolean, default=False)
    substitute_sku = Column(String, nullable=True)
    substitute_name = Column(String, nullable=True)
    survey_status = Column(String, default="pending")  # pending | sent | answered | expired | auto
    survey_expires_at = Column(DateTime, nullable=True)
    order = relationship("Order", back_populates="lines")


class Notification(Base):
    __tablename__ = "notifications"
    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    order_id = Column(Integer, ForeignKey("orders.id"), nullable=True)
    order_line_id = Column(Integer, nullable=True)
    type = Column(String, nullable=False)  # substitution_alert | survey | order_update | points_awarded
    message = Column(Text, nullable=False)
    read = Column(Boolean, default=False)
    created_at = Column(DateTime, default=datetime.utcnow)
    user = relationship("User", back_populates="notifications")
    order = relationship("Order", back_populates="notifications")


class SubstitutionSurvey(Base):
    __tablename__ = "substitution_surveys"
    id = Column(Integer, primary_key=True, index=True)
    order_line_id = Column(Integer, ForeignKey("order_lines.id"), nullable=False)
    options = Column(Text, nullable=False)  # JSON array of {sku, name, price}
    selected_sku = Column(String, nullable=True)
    selected_name = Column(String, nullable=True)
    expires_at = Column(DateTime, nullable=False)
    status = Column(String, default="pending")  # pending | answered | expired | auto_selected
    created_at = Column(DateTime, default=datetime.utcnow)


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def init_db():
    Base.metadata.create_all(bind=engine)
