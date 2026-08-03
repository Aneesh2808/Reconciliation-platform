"""MT940 adapter — parse a SWIFT MT940 statement into the common schema.

A bank statement is just another 'external' feed, so this must emit the exact
same shape as csv_adapter. Values stay as text (cleaning coerces types next).
"""
from __future__ import annotations
import mt940
import pandas as pd

# Reuse the one contract so both adapters are guaranteed identical in shape.
try:
    from .csv_adapter import SCHEMA          # when imported as src.parsers.mt940_adapter
except ImportError:
    from csv_adapter import SCHEMA           # when run as a plain script


def load_mt940(path: str) -> pd.DataFrame:
    """Read one MT940 .sta file -> common-schema DataFrame (source='external')."""
    statement = mt940.parse(path)

    rows = []
    for t in statement:
        d = t.data
        # txn_id: prefer the customer reference, fall back to bank / statement ref
        txn_id = (d.get("customer_reference")
                  or d.get("bank_reference")
                  or d.get("transaction_reference"))
        rows.append({
            "txn_id":       txn_id,
            "amount":       str(d["amount"].amount),                  # Decimal -> text
            "currency":     d.get("currency") or d["amount"].currency,
            "value_date":   d["date"].isoformat(),                    # Date -> 'YYYY-MM-DD'
            "counterparty": (d.get("transaction_details") or "").strip(),
            "direction":    "CREDIT" if str(d.get("status", "")).startswith("C") else "DEBIT",
            "source":       "external",
        })

    if not rows:
        return pd.DataFrame(columns=SCHEMA)          # empty statement -> empty, right shape
    return pd.DataFrame(rows)[SCHEMA].copy()          # enforce identical column order


if __name__ == "__main__":
    from csv_adapter import load_csv
    ext_csv = load_csv("data/external.csv", "external")
    ext_mt940 = load_mt940("data/statement.sta")
    print("csv external :", ext_csv.shape,  list(ext_csv.columns))
    print("mt940        :", ext_mt940.shape, list(ext_mt940.columns))
    print("same shape (cols in same order):", list(ext_csv.columns) == list(ext_mt940.columns))
    print(ext_mt940.head(3).to_string(index=False))