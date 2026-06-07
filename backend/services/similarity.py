"""
Product similarity engine.
Uses TF-IDF on product names + category/SKU matching to find substitutes.
"""
import os
import sys
import json
import re
from typing import List, Dict

# Extract keywords from a product name for matching
def _tokenize(name: str) -> set:
    name = name.lower()
    # Remove sizes like "200 ml", "1.5 l", "6 piezas"
    name = re.sub(r"\d+(\.\d+)?\s*(ml|l|gr|kg|pz|piezas|un|unidades|lt)", "", name)
    tokens = set(re.findall(r"[a-záéíóúñü]{3,}", name))
    # Remove generic stopwords
    stopwords = {"con", "del", "sin", "para", "una", "los", "las", "por",
                 "botella", "paquete", "tetra", "pack", "lata", "bote",
                 "envase", "garrafa", "pieza", "piezas", "caja", "bolsa"}
    return tokens - stopwords


def _jaccard(a: set, b: set) -> float:
    if not a and not b:
        return 0.0
    return len(a & b) / len(a | b)


def find_substitutes(
    requested_sku: str,
    requested_name: str,
    candidate_products: List[Dict],
    top_n: int = 5,
    original_price: float = 0.0
) -> List[Dict]:
    """
    Find the most similar products to the requested one from the candidates list.
    Each candidate: {"sku": str, "name": str, "price": float, "stock": int}
    Returns sorted list by similarity desc, excluding the original SKU.
    Deduplicates by name — when multiple products share the same name, keeps the
    one with price closest to the original (widest price spread across results).
    """
    req_tokens = _tokenize(requested_name)
    req_name_key = re.sub(r"\s+", " ", requested_name.strip().lower())

    scored = []
    for prod in candidate_products:
        if prod["sku"] == requested_sku:
            continue
        if prod.get("stock", 0) <= 0:
            continue
        # Skip products with the exact same normalized name (same product, different SKU)
        prod_name_key = re.sub(r"\s+", " ", prod["name"].strip().lower())
        if prod_name_key == req_name_key:
            continue
        sim = _jaccard(req_tokens, _tokenize(prod["name"]))
        # Require meaningful similarity — shared brand+category tokens, not just container words
        if sim > 0.25:
            scored.append({**prod, "similarity": round(sim, 3)})

    scored.sort(key=lambda x: x["similarity"], reverse=True)

    # Deduplicate by normalized name — when products share the same name they are
    # the same item in different presentations.  We pick representatives that span
    # the available price range so the customer sees meaningful choices.
    name_groups: dict = {}  # name_key → list of candidates
    for item in scored:
        key = re.sub(r"\s+", " ", item["name"].strip().lower())
        name_groups.setdefault(key, []).append(item)

    # From each name group pick one representative.
    # Prefer the option closest in price to the original; if no original price,
    # pick the cheapest.
    representatives = []
    for key, group in name_groups.items():
        if original_price and original_price > 0:
            rep = min(group, key=lambda x: abs(x.get("price", 0) - original_price))
        else:
            rep = min(group, key=lambda x: x.get("price", 0))
        # Skip candidates whose price is wildly different (bulk packs vs single units)
        price = rep.get("price", 0)
        if original_price and original_price > 0 and price > 0:
            ratio = price / original_price
            if ratio > 3.0 or ratio < 0.1:
                continue
        # Annotate with price diff label for the UI
        if original_price and original_price > 0:
            diff_pct = (price - original_price) / original_price * 100
            if diff_pct < -10:
                rep = {**rep, "price_label": f"−{abs(diff_pct):.0f}% vs tu pedido"}
            elif diff_pct > 10:
                rep = {**rep, "price_label": f"+{diff_pct:.0f}% vs tu pedido"}
            else:
                rep = {**rep, "price_label": "Precio similar"}
        representatives.append(rep)

    representatives.sort(key=lambda x: x["similarity"], reverse=True)
    return representatives[:top_n]


def best_substitute(requested_sku: str, requested_name: str, candidate_products: List[Dict]) -> Dict:
    """Return the single best substitute."""
    results = find_substitutes(requested_sku, requested_name, candidate_products, top_n=1)
    return results[0] if results else None
