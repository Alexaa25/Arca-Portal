"""
Substitution risk predictor.

Uses a lookup-based approach derived from DB1 (substitution history):
- SKUs with confirmed substitution history → high risk (0.6 to 0.9)
- SKUs not in history but same business_unit → medium risk (0.25)
- Unknown SKUs → low default (0.15)

Also applies quantity scaling: large orders carry higher risk.
"""
import os
import pickle

MODEL_PATH = os.path.join(os.path.dirname(__file__), "model.pkl")
ENCODERS_PATH = os.path.join(os.path.dirname(__file__), "encoders.pkl")

_loaded = False
_sub_counts: dict = {}      # sku → number of times substituted
_max_count: int = 1
_high_risk_bu: set = set()  # business units with high substitution rates


def _load():
    global _loaded, _sub_counts, _max_count, _high_risk_bu
    if _loaded:
        return
    _loaded = True
    if os.path.exists(ENCODERS_PATH):
        with open(ENCODERS_PATH, "rb") as f:
            data = pickle.load(f)
        _sub_counts = data.get("sub_counts", {})
        _max_count = max(_sub_counts.values()) if _sub_counts else 1
        # Build set of business units that appear in substitution records
        _high_risk_bu = set(data.get("high_risk_bu", [1, 8]))


def _normalize_sku(sku) -> str:
    """Normalize SKU to match sub_counts keys. Converts '1469.0' → '1469'."""
    s = str(sku)
    if '.' in s and 'e' not in s.lower():
        try:
            return str(int(float(s)))
        except ValueError:
            pass
    return s


def predict_substitution_probability(sku: str, cedis: str, pais: str, business_unit: int, quantity: int) -> float:
    """Return probability [0,1] that this order line will need a substitution."""
    _load()

    sku_str = _normalize_sku(sku)
    sub_count = _sub_counts.get(sku_str, 0)

    if sub_count > 0:
        # Known high-risk SKU: scale probability by substitution frequency
        # min 0.55, max 0.92 based on how often it's been substituted
        normalized = min(sub_count / max(_max_count, 1), 1.0)
        base_prob = 0.55 + 0.37 * normalized
    elif int(business_unit) in _high_risk_bu:
        base_prob = 0.25
    else:
        base_prob = 0.15

    # Quantity penalty: large orders harder to fulfill
    qty = max(1, int(quantity))
    qty_factor = min(1.0 + (qty - 1) * 0.005, 1.15)  # up to +15% for very large orders

    final_prob = min(base_prob * qty_factor, 0.95)
    return round(final_prob, 4)
