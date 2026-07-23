"""Classifier — turn technical match reasons into business break types.

The matcher says *whether* a row broke. This says *what kind*, *whose problem*,
and *how much anyone should care*:

    break_type     fund-accounting vocabulary, not engineer vocabulary
    cash_or_stock  which reconciliation the break belongs to
    severity       materiality — absolute AND relative

The interesting rule is materiality. A flat EUR1 tolerance is blunt: EUR1 off on
EUR50,000 is FX noise, EUR1 off on EUR120 is a keying error. So an amount break is
re-tested *relatively* (diff / amount); tiny ratios become fx_rounding. And
because a small ratio of a huge number is still real money, an absolute
material_amount can escalate it straight back up.

corporate_action is defined in the taxonomy but never fires on the current feed:
detecting dividends/splits needs instrument and event data the Phase-1 generator
does not produce. Left honest rather than faked.
"""
from __future__ import annotations
import datetime as dt
from decimal import Decimal
import pandas as pd
import yaml

# --- taxonomy -------------------------------------------------------------
AMOUNT_MISMATCH = "amount_mismatch"
FX_ROUNDING = "fx_rounding"
SETTLEMENT_LAG = "settlement_lag"
NAME_MISMATCH = "name_mismatch"
MISSING_EXTERNAL = "missing_external"
MISSING_INTERNAL = "missing_internal"
CORPORATE_ACTION = "corporate_action"          # defined; needs instrument data to fire

BREAK_TYPES = [AMOUNT_MISMATCH, FX_ROUNDING, SETTLEMENT_LAG, NAME_MISMATCH,
               MISSING_EXTERNAL, MISSING_INTERNAL, CORPORATE_ACTION]

# base severity per type; escalated below by materiality / ageing
BASE_SEVERITY = {
    MISSING_EXTERNAL: "HIGH",
    MISSING_INTERNAL: "HIGH",
    AMOUNT_MISMATCH: "HIGH",
    SETTLEMENT_LAG: "MEDIUM",
    NAME_MISMATCH: "LOW",
    FX_ROUNDING: "LOW",
    CORPORATE_ACTION: "MEDIUM",
}

BREAK_COLS = ["txn_id", "break_type", "cash_or_stock",
              "amount_diff", "days_diff", "severity", "status", "created_at"]

# columns that, if present and populated, mean the row is a securities movement
STOCK_HINT_COLS = ["instrument", "isin", "sedol", "quantity", "units"]


def load_classification_config(path: str = "config.yaml") -> dict:
    with open(path) as fh:
        cfg = yaml.safe_load(fh)
    return cfg.get("classification", {})


def _reference(internal: pd.DataFrame, external: pd.DataFrame) -> pd.DataFrame:
    """One row per txn_id carrying the amount, preferring our own books.

    Needed because relative materiality is diff / amount, and the matcher's
    result frame only carries the diff.
    """
    keep = [c for c in ("txn_id", "amount", "counterparty", "value_date", "currency")
            if c in internal.columns]
    hints = [c for c in STOCK_HINT_COLS if c in internal.columns or c in external.columns]
    both = pd.concat([internal[keep + [c for c in hints if c in internal.columns]],
                      external[keep + [c for c in hints if c in external.columns]]],
                     ignore_index=True)
    return both.drop_duplicates(subset="txn_id", keep="first")   # internal wins


def _tag_cash_or_stock(df: pd.DataFrame) -> pd.Series:
    """CASH unless the row carries securities identifiers.

    A real rule, not a constant: the day a custodian position feed lands with an
    ISIN or quantity column, this starts returning STOCK with no code change.
    On the current cash-only feed it returns CASH for every row.
    """
    present = [c for c in STOCK_HINT_COLS if c in df.columns]
    if not present:
        return pd.Series("CASH", index=df.index)
    is_stock = df[present].notna().any(axis=1)
    return pd.Series(["STOCK" if s else "CASH" for s in is_stock], index=df.index)


def classify(results: pd.DataFrame,
             internal: pd.DataFrame,
             external: pd.DataFrame,
             fx_rounding_pct: float = 0.001,
             material_amount: float = 10_000.0,
             stale_days: int = 30,
             run_date: dt.date | None = None,
             **_) -> pd.DataFrame:
    """results (from match) -> one row per BREAK, ready for the breaks table."""
    pct = Decimal(str(fx_rounding_pct))
    material = Decimal(str(material_amount))
    run_date = run_date or dt.date.today()

    breaks = results.loc[results["status"] == "BREAK"].copy()
    if breaks.empty:
        return pd.DataFrame(columns=BREAK_COLS)

    breaks = breaks.merge(_reference(internal, external), on="txn_id", how="left")

    reason = breaks["reason"].fillna("")
    has_amount = reason.str.contains("amount_break")
    has_date = reason.str.contains("date_break")
    has_name = reason.str.contains("name_break")

    # relative materiality, computed only where we have both numbers
    def ratio(row):
        d, a = row["amount_diff"], row["amount"]
        if pd.isna(d) or pd.isna(a) or a == 0:
            return None
        return Decimal(d) / Decimal(a)

    rel = breaks.apply(ratio, axis=1)
    immaterial = rel.map(lambda r: r is not None and r <= pct)

    # priority: money first, then timing, then reference data
    bt = pd.Series(pd.NA, index=breaks.index, dtype="object")
    bt[reason == MISSING_EXTERNAL] = MISSING_EXTERNAL
    bt[reason == MISSING_INTERNAL] = MISSING_INTERNAL
    bt[bt.isna() & has_amount & immaterial] = FX_ROUNDING
    bt[bt.isna() & has_amount] = AMOUNT_MISMATCH
    bt[bt.isna() & has_date] = SETTLEMENT_LAG
    bt[bt.isna() & has_name] = NAME_MISMATCH
    breaks["break_type"] = bt

    breaks["cash_or_stock"] = _tag_cash_or_stock(breaks)

    sev = breaks["break_type"].map(BASE_SEVERITY).fillna("MEDIUM")
    # a small ratio of a very large number is still real money
    big = breaks["amount_diff"].map(lambda d: d is not None and pd.notna(d) and Decimal(d) >= material)
    sev[big] = "HIGH"
    # a lag that never clears stops being a lag
    stale = breaks["days_diff"].fillna(0) >= stale_days
    sev[(breaks["break_type"] == SETTLEMENT_LAG) & stale] = "HIGH"
    breaks["severity"] = sev

    breaks["status"] = "OPEN"          # closed later by an analyst / next run
    breaks["created_at"] = run_date

    return breaks[BREAK_COLS].copy()


if __name__ == "__main__":
    from src.parsers.csv_adapter import load_csv
    from src.parsers.cleaning import clean
    from src.matching.matching import match, load_config

    cfg = load_config("config.yaml")
    ccfg = load_classification_config("config.yaml")

    internal = clean(load_csv("data/internal.csv", "internal"))
    external = clean(load_csv("data/external.csv", "external"))
    results = match(internal, external, **cfg)
    breaks = classify(results, internal, external, **ccfg)

    print("classification config:", ccfg)
    print("\nbreaks:", len(breaks))
    print("\nbreak_type:")
    print(breaks["break_type"].value_counts().to_string())
    print("\nseverity:")
    print(breaks["severity"].value_counts().to_string())
    print("\ncash_or_stock:")
    print(breaks["cash_or_stock"].value_counts().to_string())
    print("\nseverity x break_type:")
    print(pd.crosstab(breaks["break_type"], breaks["severity"]).to_string())
    print("\nsample:")
    print(breaks.head(5).to_string(index=False))