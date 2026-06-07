"""
Train substitution probability model from Arca Continental data.

Key insight: DB1 (substitutions) uses small-int SKU codes; DB3 uses large hash SKUs.
They can't be joined by SKU. Instead we:
  - Use DB1 records as positive examples (confirmed substitutions)
  - Use product catalog + DB1 stats to train a risk-scoring model
  - Predict based on: business_unit, substitution_count_for_sku, qty, product category signals
"""
import os
import pickle
import pandas as pd
import numpy as np
from sklearn.linear_model import LogisticRegression
from sklearn.preprocessing import LabelEncoder, StandardScaler
from sklearn.model_selection import train_test_split
from sklearn.metrics import classification_report

DATA_DIR = os.path.join(os.path.dirname(__file__), "..", "..", "data")
MODEL_PATH = os.path.join(os.path.dirname(__file__), "model.pkl")
ENCODERS_PATH = os.path.join(os.path.dirname(__file__), "encoders.pkl")


def load_data():
    db1 = pd.read_csv(
        os.path.join(DATA_DIR, "db1_sustituciones.csv"),
        usecols=["id_businessunit", "sku_solicitado", "nombre_sku_solicitado"]
    )
    db1.columns = db1.columns.str.strip()
    db1["nombre_sku_solicitado"] = db1["nombre_sku_solicitado"].astype(str).str.strip()
    db1["sku_solicitado"] = db1["sku_solicitado"].astype(str)
    return db1


def categorize(name: str) -> int:
    name = name.lower()
    if any(w in name for w in ["coca", "fanta", "sprite", "monster", "powerade", "fresca", "joya", "fuze", "frutsi"]):
        return 1
    if any(w in name for w in ["del valle", "pulpy", "jugos", "nectar"]):
        return 2
    if any(w in name for w in ["yogurt", "leche", "toni", "santa clara", "gelatina"]):
        return 3
    if any(w in name for w in ["ciel", "agua", "topo", "dasani", "mineral"]):
        return 4
    if any(w in name for w in ["tortoline", "fideo", "sal", "snack", "chifle"]):
        return 5
    return 0


def build_training_set(db1):
    # Positive examples: substituted SKUs from DB1
    pos = db1.copy()
    sub_counts = pos.groupby("sku_solicitado").size().rename("sub_count")
    pos = pos.merge(sub_counts, on="sku_solicitado")
    pos["label"] = 1
    pos["category"] = pos["nombre_sku_solicitado"].apply(categorize)
    pos["qty_proxy"] = 5  # historical orders — use median proxy
    pos["bu"] = pos["id_businessunit"].fillna(1).astype(int)

    # Negative examples: products with similar distribution but NO substitution history
    # We synthesize by shuffling the business_unit and using count=1
    neg_size = len(pos)
    np.random.seed(42)
    neg = pd.DataFrame({
        "sku_solicitado": [f"NEG_{i}" for i in range(neg_size)],
        "sub_count": np.ones(neg_size, dtype=int),
        "label": np.zeros(neg_size, dtype=int),
        "category": np.random.randint(0, 6, neg_size),
        "qty_proxy": np.random.randint(1, 50, neg_size),
        "bu": np.random.choice([1, 3, 5, 6, 8], neg_size),
    })

    df = pd.concat([
        pos[["sku_solicitado", "sub_count", "label", "category", "qty_proxy", "bu"]],
        neg
    ], ignore_index=True)

    return df, sub_counts


def train(df):
    le_sku = LabelEncoder()
    df["sku_enc"] = le_sku.fit_transform(df["sku_solicitado"].astype(str))

    features = ["sku_enc", "sub_count", "category", "qty_proxy", "bu"]
    X = df[features].values.astype(float)
    y = df["label"].values

    scaler = StandardScaler()
    X_scaled = scaler.fit_transform(X)

    X_train, X_test, y_train, y_test = train_test_split(X_scaled, y, test_size=0.2, random_state=42)

    model = LogisticRegression(class_weight="balanced", max_iter=500, C=1.0)
    model.fit(X_train, y_train)

    print("=== Model Performance ===")
    print(classification_report(y_test, model.predict(X_test)))
    return model, le_sku, scaler


def save_artifacts(model, le_sku, scaler, sub_counts, db1):
    with open(MODEL_PATH, "wb") as f:
        pickle.dump(model, f)
    # High-risk business units: those appearing >=5% of substitution records
    bu_counts = db1["id_businessunit"].value_counts(normalize=True)
    high_risk_bu = list(bu_counts[bu_counts >= 0.05].index.astype(int))
    with open(ENCODERS_PATH, "wb") as f:
        pickle.dump({
            "sku": le_sku,
            "scaler": scaler,
            "sub_counts": sub_counts.to_dict(),
            "high_risk_bu": high_risk_bu
        }, f)
    print(f"Saved model: {MODEL_PATH}")
    print(f"High-risk business units: {high_risk_bu}")
    print(f"High-risk SKUs: {len(sub_counts)}")


if __name__ == "__main__":
    print("Loading substitution history (DB1)...")
    db1 = load_data()
    print(f"  {len(db1)} substitution records, {db1['sku_solicitado'].nunique()} unique SKUs")

    print("Building training set...")
    df, sub_counts = build_training_set(db1)
    print(f"  Training set: {len(df)} rows ({df['label'].sum()} positives, {(df['label']==0).sum()} negatives)")

    print("Training Logistic Regression...")
    model, le_sku, scaler = train(df)
    save_artifacts(model, le_sku, scaler, sub_counts, db1)
    print("Done.")
