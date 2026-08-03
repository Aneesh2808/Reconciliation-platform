"""CSV adapter — load a CSV feed into the common schema.

Raw values only. Type coercion (Decimal amounts, parsed dates) is cleaning's job,
so the pipeline stays source-blind and the adapter stays tiny.
"""
from __future__ import annotations
import pandas as pd

# The contract every source must satisfy.
SCHEMA = ["txn_id", "amount", "currency", "value_date",
          "counterparty", "direction", "source"]


def load_csv(path: str, source: str) -> pd.DataFrame:
    """Read one CSV feed -> common-schema DataFrame.

    Args:
        path:   CSV file path (e.g. data/internal.csv).
        source: 'internal' or 'external' — stamped onto every row.

    Everything is read as text (dtype=str) on purpose: pandas would otherwise
    turn amounts into float and lose exact cents. Cleaning converts types next.
    """
    df = pd.read_csv(path, dtype=str)

    required = [c for c in SCHEMA if c != "source"]
    missing = [c for c in required if c not in df.columns]
    if missing:
        raise ValueError(f"{path}: missing required columns {missing}")

    df["source"] = source          # stamp/override — never trust the file's own value
    return df[SCHEMA].copy()        # canonical column order, drop any extras


if __name__ == "__main__":
    # smoke test against the Phase-1 files
    internal = load_csv("data/internal.csv", "internal")
    external = load_csv("data/external.csv", "external")
    print("internal:", internal.shape, "| external:", external.shape)
    print("columns match schema:", list(internal.columns) == SCHEMA)
    print(internal.head(3).to_string(index=False))