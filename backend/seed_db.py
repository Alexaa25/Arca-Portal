"""
Seed the database with products extracted from the Arca Continental CSV data.
Also imports a sample of historical orders for demo purposes.
Run once after first startup: python seed_db.py
"""
import sys
import os
import json
import re

sys.path.insert(0, os.path.dirname(__file__))

import pandas as pd
from database import init_db, SessionLocal, Product, User, Order, OrderLine
from auth import hash_password

DATA_DIR = os.path.join(os.path.dirname(__file__), "..", "data")


def extract_products():
    """Extract unique products from order lines (DB3) and substitution history (DB1)."""
    db3 = pd.read_csv(os.path.join(DATA_DIR, "db3_lineas.csv"))
    db1 = pd.read_csv(os.path.join(DATA_DIR, "db1_sustituciones.csv"))
    db2 = pd.read_csv(os.path.join(DATA_DIR, "db2_pedidos.csv"))

    db3.columns = db3.columns.str.strip()
    db1.columns = db1.columns.str.strip()
    db2.columns = db2.columns.str.strip()

    # Combine SKUs from DB3
    prods3 = db3[["sku_solicitado", "nombre_sku_solicitado"]].drop_duplicates()
    prods3.columns = ["sku", "name"]

    # Combine substitute SKUs from DB1
    prods1a = db1[["sku_solicitado", "nombre_sku_solicitado"]].drop_duplicates()
    prods1a.columns = ["sku", "name"]
    prods1b = db1[["sku_solicitado_cambio", "nombre_sku_solicitado_cambio"]].drop_duplicates()
    prods1b.columns = ["sku", "name"]

    all_prods = pd.concat([prods3, prods1a, prods1b]).drop_duplicates(subset=["sku"])
    all_prods["sku"] = all_prods["sku"].astype(str)
    all_prods["name"] = all_prods["name"].astype(str).str.strip()
    all_prods = all_prods[all_prods["name"].str.len() > 2]

    # Categorize products
    def categorize(name):
        name_l = name.lower()
        if any(w in name_l for w in ["coca", "fanta", "sprite", "fresca", "monster", "powerade", "del valle", "fuze", "frutsi", "joya", "pulpy"]):
            return "Bebidas"
        if any(w in name_l for w in ["yogurt", "leche", "toni", "gelatina", "santa clara"]):
            return "Lácteos"
        if any(w in name_l for w in ["ciel", "topo chico", "dasani", "agua"]):
            return "Agua"
        if any(w in name_l for w in ["tortoline", "fideo", "lonchys", "sal"]):
            return "Snacks"
        if any(w in name_l for w in ["tarjeta", "telefonía", "claro"]):
            return "Servicios"
        return "Otros"

    all_prods["category"] = all_prods["name"].apply(categorize)

    # Business unit from DB1
    bu_map = {}
    for _, row in db1.iterrows():
        bu_map[str(row["sku_solicitado"])] = int(row["id_businessunit"])

    def get_bu(sku):
        return bu_map.get(str(sku), 1)

    all_prods["business_unit"] = all_prods["sku"].apply(get_bu)

    # Assign mock prices based on category
    price_map = {
        "Bebidas": (15.0, 250.0),
        "Lácteos": (8.0, 80.0),
        "Agua": (10.0, 60.0),
        "Snacks": (5.0, 40.0),
        "Servicios": (5.0, 50.0),
        "Otros": (10.0, 100.0)
    }

    import random
    random.seed(42)

    def mock_price(cat):
        lo, hi = price_map.get(cat, (10.0, 100.0))
        return round(random.uniform(lo, hi), 2)

    all_prods["price"] = all_prods["category"].apply(mock_price)
    all_prods["stock"] = [random.randint(10, 500) for _ in range(len(all_prods))]

    return all_prods


def seed_products(db, prods_df):
    existing = db.query(Product).count()
    if existing > 0:
        print(f"Products already seeded ({existing} products). Skipping.")
        return

    products = []
    for _, row in prods_df.iterrows():
        p = Product(
            sku=str(row["sku"]),
            name=row["name"][:200],
            category=row["category"],
            price=float(row["price"]),
            stock=int(row["stock"]),
            business_unit=int(row["business_unit"])
        )
        products.append(p)

    db.bulk_save_objects(products)
    db.commit()
    print(f"Seeded {len(products)} products.")


def seed_sample_orders(db):
    """Import a small sample of historical orders for demo."""
    if db.query(Order).count() > 0:
        print("Orders already seeded. Skipping.")
        return

    db2 = pd.read_csv(os.path.join(DATA_DIR, "db2_pedidos.csv"))
    db3 = pd.read_csv(os.path.join(DATA_DIR, "db3_lineas.csv"))
    db1 = pd.read_csv(os.path.join(DATA_DIR, "db1_sustituciones.csv"))

    db2.columns = db2.columns.str.strip()
    db3.columns = db3.columns.str.strip()
    db1.columns = db1.columns.str.strip()

    db2["id_pedido"] = db2["id_pedido"].astype(str)
    db3["id_pedido"] = db3["id_pedido"].astype(str)
    db1["id_pedido"] = db1["id_pedido"].astype(str)

    # Get client user
    client = db.query(User).filter(User.role == "client").first()
    if not client:
        print("No client user found. Skipping order seed.")
        return

    # Import 20 sample orders
    sample_orders = db2.head(20)
    sub_keys = set(zip(db1["id_pedido"], db1["sku_solicitado"].astype(str)))

    imported = 0
    for _, ord_row in sample_orders.iterrows():
        pid = str(ord_row["id_pedido"])
        lines_df = db3[db3["id_pedido"] == pid]
        if lines_df.empty:
            continue

        try:
            status = str(ord_row.get("status_final", "Registrado"))
            if status not in ("Entregado", "Registrado", "En camino", "En preparación"):
                status = "Entregado"
            total = float(ord_row.get("Total", 0) or 0)
            subtotal = float(ord_row.get("SubTotal", 0) or 0)

            order = Order(
                customer_id=client.id,
                cedis=str(ord_row.get("cedis", "3804")),
                status=status,
                subtotal=subtotal,
                total=total,
                country=str(ord_row.get("pais", "México")),
                sap_order_id=f"SAP{pid[:8]}"
            )
            db.add(order)
            db.flush()

            for _, line_row in lines_df.iterrows():
                sku = str(line_row["sku_solicitado"])
                was_subst = (pid, sku) in sub_keys
                ol = OrderLine(
                    order_id=order.id,
                    sku=sku,
                    product_name=str(line_row["nombre_sku_solicitado"]).strip()[:200],
                    quantity=int(line_row.get("Quantity", 1) or 1),
                    unit_price=0.0,
                    status=str(line_row.get("Status", "Registrado")),
                    needs_substitution=was_subst,
                    substitution_probability=0.6 if was_subst else 0.1
                )
                db.add(ol)

            imported += 1
        except Exception as e:
            db.rollback()
            print(f"  Skipping order {pid}: {e}")
            continue

    db.commit()
    print(f"Seeded {imported} sample orders.")


if __name__ == "__main__":
    print("Initializing database...")
    init_db()
    db = SessionLocal()
    try:
        print("Extracting products from CSV data...")
        prods_df = extract_products()
        print(f"Found {len(prods_df)} unique products.")
        seed_products(db, prods_df)
        seed_sample_orders(db)
        print("\nDatabase seeded successfully!")
        print("\nProduct categories:")
        for cat, count in prods_df["category"].value_counts().items():
            print(f"  {cat}: {count}")
    finally:
        db.close()
