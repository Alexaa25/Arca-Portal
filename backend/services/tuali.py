"""
Tuali API integration (mock).
In production, replace these with real HTTP calls to Tuali's API endpoints.
"""
import json
import logging
from typing import List, Dict, Optional
from datetime import datetime

logger = logging.getLogger(__name__)

TUALI_BASE_URL = "https://api.tuali.com.mx/v1"  # placeholder
TUALI_API_KEY = "TUALI_API_KEY_PLACEHOLDER"


def send_substitution_alert(
    tuali_user_id: str,
    order_id: int,
    original_product: str,
    alternatives: List[Dict],
    survey_url: str
) -> Dict:
    """Notify client via Tuali that their product may be substituted."""
    payload = {
        "user_id": tuali_user_id,
        "notification_type": "substitution_alert",
        "title": "Aviso sobre tu pedido",
        "body": f"El producto '{original_product}' podría no estar disponible. "
                f"Por favor elige una alternativa.",
        "data": {
            "order_id": order_id,
            "original_product": original_product,
            "alternatives": alternatives,
            "survey_url": survey_url,
            "action": "open_survey"
        },
        "sent_at": datetime.utcnow().isoformat()
    }
    # MOCK: log and return success
    logger.info(f"[TUALI] Substitution alert sent to user {tuali_user_id}: {json.dumps(payload, ensure_ascii=False)}")
    return {"status": "sent", "tuali_notification_id": f"mock-{order_id}-{tuali_user_id}"}


def send_order_status_update(tuali_user_id: str, order_id: int, new_status: str) -> Dict:
    """Push order status update to client via Tuali."""
    messages = {
        "En preparación": "Tu pedido está siendo preparado.",
        "En camino": "¡Tu pedido está en camino!",
        "Entregado": "Tu pedido ha sido entregado. ¡Gracias por tu preferencia!"
    }
    body = messages.get(new_status, f"Tu pedido cambió de estado: {new_status}")
    payload = {
        "user_id": tuali_user_id,
        "notification_type": "order_status",
        "title": f"Pedido #{order_id} — {new_status}",
        "body": body,
        "data": {"order_id": order_id, "status": new_status}
    }
    logger.info(f"[TUALI] Status update to {tuali_user_id}: {new_status}")
    return {"status": "sent"}


def award_loyalty_points(tuali_user_id: str, points: int, reason: str, order_id: int) -> Dict:
    """Award Tuali loyalty/rewards points to a client."""
    payload = {
        "user_id": tuali_user_id,
        "points": points,
        "reason": reason,
        "order_id": order_id,
        "awarded_at": datetime.utcnow().isoformat()
    }
    logger.info(f"[TUALI] Awarded {points} loyalty points to user {tuali_user_id}: {reason}")
    return {
        "status": "awarded",
        "points_awarded": points,
        "tuali_transaction_id": f"mock-pts-{order_id}-{tuali_user_id}"
    }
