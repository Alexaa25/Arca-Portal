"""
SAP / SAPeo integration (mock).
In production, replace with real SAP BAPI/RFC calls or REST API.
"""
import logging
import random
import string
from typing import List, Dict
from datetime import datetime

logger = logging.getLogger(__name__)


def _generate_sap_order_id() -> str:
    return "SAP" + "".join(random.choices(string.digits, k=10))


def submit_order_to_sap(order_id: int, customer_id: str, cedis: str, lines: List[Dict]) -> Dict:
    """Submit a confirmed order to SAP for fulfillment."""
    sap_order_id = _generate_sap_order_id()
    payload = {
        "sap_order_id": sap_order_id,
        "internal_order_id": order_id,
        "customer_id": customer_id,
        "cedis": cedis,
        "lines": lines,
        "submitted_at": datetime.utcnow().isoformat()
    }
    logger.info(f"[SAP] Order {order_id} submitted → SAP ID: {sap_order_id}, CEDIS: {cedis}")
    return {
        "status": "accepted",
        "sap_order_id": sap_order_id,
        "estimated_dispatch": "24-48 hours"
    }


def notify_cedis_transport(cedis: str, sap_order_id: str, lines: List[Dict]) -> Dict:
    """Send transport order to the CEDIS once operator has acknowledged."""
    logger.info(f"[SAP] Transport order sent to CEDIS {cedis} for SAP order {sap_order_id}")
    return {
        "status": "dispatched_to_cedis",
        "cedis": cedis,
        "sap_order_id": sap_order_id,
        "transport_reference": f"TRANS-{cedis}-{sap_order_id}"
    }
