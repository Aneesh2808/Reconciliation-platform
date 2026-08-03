"""Cleaning — normalize a common-schema DataFrame so downstream can trust it.

Source-blind: takes whatever an adapter produced (CSV or MT940) and returns the
same columns with consistent, comparable values. Idempotent: running it twice
changes nothing.
"""
from __future__ import annotations
from decimal import Decimal, InvalidOperation
import pandas as pd

try:
    from .csv_adapter import SCHEMA          # when imported as src.parsers.cleaning
except ImportError:
    from csv_adapter import SCHEMA           # when run as a plain script


def _to_decimal(x):
    """Exact money. Build Decimal from text so cents never drift through float."""
    if x is None or (isinstance(x, float) and pd.isna(x)):
        return None
    s = str(x).strip().replace(",", "")       # tolerate a stray thousands separator
    try:
        return Decimal(s)
    except InvalidOperation:
        return None


def clean(df: pd.DataFrame) -> pd.DataFrame:
    df = df.copy()

    # 1. strip whitespace on every text cell -> removes stray '\r' from CRLF files
    for col in df.columns:
        df[col] = df[col].map(lambda v: v.strip() if isinstance(v, str) else v)

    # 2. canonical casing
    df["currency"] = df["currency"].str.upper()
    df["direction"] = df["direction"].str.upper()
    df["counterparty"] = df["counterparty"].str.upper()   # UPPER keeps HSBC/JP intact

    # 3. money -> exact Decimal, sign dropped (direction already carries D/C)
    df["amount"] = df["amount"].map(_to_decimal).map(
        lambda d: abs(d) if d is not None else None)

    # 4. value_date -> real date object (unparseable -> NaT)
    df["value_date"] = pd.to_datetime(df["value_date"], errors="coerce").dt.date

    return df[SCHEMA].copy()


if __name__ == "__main__":
    from csv_adapter import load_csv
    from mt940_adapter import load_mt940

    internal = clean(load_csv("data/internal.csv", "internal"))
    mt940 = clean(load_mt940("data/statement.sta"))

    print("internal:", internal.shape, "| mt940:", mt940.shape)
    print("\ndtypes / sample values:")
    print("  amount type   :", type(internal["amount"].iloc[0]).__name__)
    print("  value_date    :", type(internal["value_date"].iloc[0]).__name__,
          "=", internal["value_date"].iloc[0])
    print("  currency      :", internal["currency"].iloc[0])
    print("\nMT940 sign landmine fixed (all amounts positive):",
          (mt940["amount"].dropna() >= 0).all())
    print(mt940.head(3).to_string(index=False))

    # idempotency proof
    once = clean(load_mt940("data/statement.sta"))
    twice = clean(once)
    print("\nidempotent (clean twice == clean once):", once.equals(twice))