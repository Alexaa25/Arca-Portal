# Arca Continental — Portal de Gestión de Pedidos

## Qué es este proyecto

Portal web full-stack para Arca Continental que resuelve el problema de sustituciones no consultadas: cuando un producto no tiene stock, el sistema notifica al cliente, le ofrece alternativas y coordina con el operador antes de enviar al transporte. Si igual se sustituye, el cliente recibe puntos de lealtad en Tuali.

## Cómo correr el proyecto

```bat
# Desde la raíz del proyecto:
start.bat
```

Esto hace automáticamente:
1. Siembra la BD con productos (si no existe)
2. Entrena el modelo ML (si no existe model.pkl)
3. Levanta el servidor en http://localhost:8000

O manualmente:
```bash
cd backend
python seed_db.py            # solo primera vez
python ml/train_model.py     # solo primera vez
python -m uvicorn main:app --host 0.0.0.0 --port 8000 --reload
```

## URLs

| URL | Descripción |
|-----|-------------|
| http://localhost:8000/ | Login |
| http://localhost:8000/dashboard | Dashboard cliente |
| http://localhost:8000/operator | Panel operador |
| http://localhost:8000/survey/{id} | Encuesta de sustitución |
| http://localhost:8000/docs | Documentación API (Swagger) |

## Cuentas demo

| Email | Contraseña | Rol |
|-------|-----------|-----|
| cliente@demo.com | demo123 | client |
| operador@demo.com | demo123 | operator |
| admin@demo.com | admin123 | admin |

## Stack técnico

- **Backend**: FastAPI (Python 3.8) + SQLAlchemy + SQLite
- **Frontend**: HTML/JS vanilla + Tailwind CSS CDN (sin Node.js — no instalado en este equipo)
- **Auth**: JWT via python-jose + passlib[bcrypt==4.0.1]
- **ML**: scikit-learn LogisticRegression + lookup table de riesgo por SKU
- **BD**: SQLite (`backend/arca_portal.db`)
- **Dependencias**: `requirements.txt` en raíz, instalar con `pip install -r requirements.txt --user`

## Estructura de carpetas

```
arca-portal/
├── start.bat                    # arranque automático
├── requirements.txt
├── CLAUDE.md                    # este archivo
├── data/
│   ├── db1_sustituciones.csv    # 3,434 registros: SKU pedido → SKU entregado
│   ├── db2_pedidos.csv          # 68,683 pedidos: cliente, CEDIS, status, totales
│   └── db3_lineas.csv           # 1,016,686 líneas de pedido
├── backend/
│   ├── main.py                  # app FastAPI: todas las rutas y lógica principal
│   ├── database.py              # modelos SQLAlchemy (User, Order, OrderLine, etc.)
│   ├── auth.py                  # JWT: hash_password, verify_password, get_current_user
│   ├── seed_db.py               # extrae productos de los CSVs y siembra la BD
│   ├── arca_portal.db           # base de datos SQLite (generada automáticamente)
│   ├── ml/
│   │   ├── train_model.py       # entrena el modelo de riesgo de sustitución
│   │   ├── predictor.py         # predictor en tiempo real (carga model.pkl lazy)
│   │   ├── model.pkl            # modelo entrenado (LogisticRegression)
│   │   └── encoders.pkl         # sub_counts por SKU + high_risk_bu
│   └── services/
│       ├── tuali.py             # mock Tuali API: notificaciones + rewards
│       ├── sap.py               # mock SAP: submit_order, notify_cedis_transport
│       └── similarity.py        # encuentra sustitutos similares (Jaccard en nombres)
└── frontend/
    ├── index.html               # login (tabs: iniciar sesión / registrarse)
    ├── dashboard.html           # cliente: catálogo, carrito, mis pedidos, tracking
    ├── operator.html            # operador: métricas, Chart.js, tabla pedidos, alertas
    └── survey.html              # encuesta de sustitución con timer countdown
```

## Modelos de datos (SQLAlchemy)

- **User**: id, email, name, password_hash, role (client/operator/admin), loyalty_points, cedis, tuali_id
- **Product**: id, sku, name, category, price, stock, business_unit
- **Order**: id, customer_id, cedis, status, subtotal, total, sap_order_id, country
- **OrderLine**: id, order_id, sku, product_name, quantity, substitution_probability, needs_substitution, substitute_sku, survey_status
- **Notification**: id, user_id, order_id, type, message, read
- **SubstitutionSurvey**: id, order_line_id, options (JSON), selected_sku, expires_at, status

## Rutas API principales

| Método | Ruta | Descripción |
|--------|------|-------------|
| POST | /api/auth/login | Login → JWT |
| POST | /api/auth/register | Registro |
| GET | /api/products | Catálogo (search, category) |
| POST | /api/orders | Crear pedido (dispara predicción ML) |
| GET | /api/orders | Listar pedidos (filtrado por rol) |
| GET | /api/orders/{id} | Detalle con líneas y encuestas |
| PUT | /api/orders/{id}/status | Cambiar estado (operador) |
| POST | /api/orders/{id}/acknowledge | Confirmar sustitutos → transporte |
| POST | /api/orders/{id}/award-points | Otorgar puntos Tuali al cliente |
| POST | /api/survey/{id}/answer | Cliente responde encuesta |
| GET | /api/metrics | KPIs y datos para gráficas (operador) |
| GET | /api/notifications | Notificaciones del usuario |
| WS | /ws/orders/{id} | WebSocket para updates en tiempo real |

## Flujo de negocio — Sustitución

```
Cliente crea pedido
      │
      ▼
Modelo ML evalúa cada línea
      │
  ┌───┴───────────────────────────┐
  │ prob ≥ 35%                    │ prob < 35%
  ▼                               ▼
Alerta a cliente                Pedido normal
  + notif Tuali               → SAP → CEDIS
  + encuesta de sustitutos
      │
      ├─ Cliente responde (≤ 30 min)
      │      └─ Notificar operador con sustituto elegido
      │
      └─ Sin respuesta → auto-seleccionar más similar
             └─ Notificar operador con auto-sustituto
                      │
                      ▼
            Operador confirma → transporte → entrega
                                    │
                            Si entregó sustituto
                                    │
                                    ▼
                         50 pts Tuali por línea sustituida
```

## Modelo ML

- **Datos de entrenamiento**: DB1 (3,434 sustituciones reales como positivos, negativos sintéticos)
- **Algoritmo**: LogisticRegression (ligero, sin problemas de memoria)
- **Predictor runtime**: lookup directo en `sub_counts` por SKU
  - SKU con historial → 55–92% según frecuencia
  - SKU desconocido en BU de alto riesgo (1, 5, 8) → 25%
  - SKU desconocido en BU de bajo riesgo → 15%
  - Cantidad grande → hasta +15% adicional
- **Umbral de alerta**: 0.35 (35%) configurable en `main.py` → `SUBSTITUTION_THRESHOLD`
- **Reentrenar**: `cd backend && python ml/train_model.py`

## Integraciones externas (mock)

Ambas están implementadas como mocks que loggean las llamadas. Para conectar APIs reales:

### Tuali (`backend/services/tuali.py`)
- `send_substitution_alert()` → notificación push de sustitución con opciones
- `send_order_status_update()` → actualización de estado del pedido
- `award_loyalty_points()` → puntos de recompensa Tuali
- Reemplazar el bloque `logger.info(...)` con `requests.post(TUALI_BASE_URL + "/...", headers={"X-API-Key": TUALI_API_KEY}, json=payload)`

### SAP (`backend/services/sap.py`)
- `submit_order_to_sap()` → registra pedido confirmado en SAP
- `notify_cedis_transport()` → orden de transporte al CEDIS
- Reemplazar con llamadas BAPI/RFC o REST API de SAP según documentación de Arca

## Configuración importante

Constantes en `backend/main.py`:
```python
SUBSTITUTION_THRESHOLD = 0.35   # umbral para disparar encuesta
SURVEY_TIMEOUT_MINUTES = 30     # minutos antes de auto-selección
LOYALTY_POINTS_PER_SUBSTITUTION = 50  # puntos por línea sustituida
```

## Nota sobre Python 3.8

Este equipo tiene Python 3.8.2. Hay advertencias de deprecación de `cryptography` y `bcrypt` que son inofensivas. El servidor funciona correctamente. La versión de bcrypt debe ser exactamente `4.0.1` (versiones más nuevas son incompatibles con passlib 1.7.4).

## Datos

- **1,908 productos** sembrados desde DB3 + DB1 (Bebidas, Lácteos, Agua, Snacks, Servicios)
- **492 SKUs de alto riesgo** identificados del historial de sustituciones
- **Business units de alto riesgo**: 1 (México Bebidas), 5 (Ecuador Bebidas), 8 (Ecuador Lácteos)
- Los IDs de pedido en los CSVs están en notación científica (ej. "9.22E+18") — no joinear DB2/DB3 por id_pedido directamente
