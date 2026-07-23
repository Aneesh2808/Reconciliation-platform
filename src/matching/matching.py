"""Matching engine — v2: TOLERANCE.

v1 judged on amount alone, so settlement lags slipped through as matches.
v2 compares amount AND date, and accepts small differences as still-matched:

    exact          -> MATCHED
    within bands   -> MATCHED_TOL      (|Δamount| <= tol AND |Δdays| <= tol)
    outside bands  -> BREAK

Bands come from config.yaml — no magic numbers in code. Money stays Decimal
end to end; the tolerance is converted to Decimal too, so float never touches
an amount.

v3 adds fuzzy counterparty on top of this.
"""
from __future__ import annotations
from decimal import Decimal
import pandas as pd
import yaml

MATCHED = "MATCHED"
MATCHED_TOL = "MATCHED_TOL"
BREAK = "BREAK"

RESULT_COLS = ["txn_id", "status", "reason", "amount_diff", "days_diff"]


def load_config(path: str = "config.yaml") -> dict:
    with open(path) as fh:
        return yaml.safe_load(fh)["matching"]


def _pair(internal: pd.DataFrame, external: pd.DataFrame) -> pd.DataFrame:
    """Outer-merge on txn_id. indicator -> which side; validate -> no silent fan-out."""
    return internal.merge(external, on="txn_id", how="outer",
                          suffixes=("_int", "_ext"),
                          indicator=True, validate="one_to_one")


def match_v2(internal: pd.DataFrame, external: pd.DataFrame,
             amount_tolerance=1.0, day_tolerance=2, **_) -> pd.DataFrame:
    """v2 — exact, else tolerance, else break. **_ swallows unused config keys."""
    amt_tol = Decimal(str(amount_tolerance))       # str() -> exact band, no float noise
    day_tol = int(day_tolerance)

    m = _pair(internal, external)
    paired = m["_merge"] == "both"
    sub = m.loc[paired]

    # magnitude of disagreement, computed on paired rows only
    amount_diff = (sub["amount_int"] - sub["amount_ext"]).map(abs)
    days_diff = (pd.to_datetime(sub["value_date_ext"], errors="coerce")
                 - pd.to_datetime(sub["value_date_int"], errors="coerce")).dt.days.abs()

    m["amount_diff"] = amount_diff                 # unpaired rows -> NaN
    m["days_diff"] = days_diff

    def full(mask):                                # subset mask -> full-frame boolean
        return mask.reindex(m.index, fill_value=False)

    amt_ok = full(amount_diff <= amt_tol)
    day_ok = full(days_diff <= day_tol)
    exact = full((amount_diff == 0) & (days_diff == 0))
    within = paired & amt_ok & day_ok & ~exact

    m["status"] = BREAK
    m.loc[exact, "status"] = MATCHED
    m.loc[within, "status"] = MATCHED_TOL

    # why it broke — precise enough for the Phase-4 classifier to build on
    m["reason"] = None
    m.loc[m["_merge"] == "left_only", "reason"] = "missing_external"
    m.loc[m["_merge"] == "right_only", "reason"] = "missing_internal"
    broke = paired & (m["status"] == BREAK)
    m.loc[broke & ~amt_ok & day_ok, "reason"] = "amount_break"
    m.loc[broke & amt_ok & ~day_ok, "reason"] = "date_break"
    m.loc[broke & ~amt_ok & ~day_ok, "reason"] = "amount_and_date_break"

    return m[RESULT_COLS].copy()


def _self_test():
    """The real data has no near-miss rows, so prove the tolerance branch works."""
    cols = ["txn_id", "amount", "currency", "value_date",
            "counterparty", "direction", "source"]
    i = pd.DataFrame([["T1", Decimal("100.00"), "EUR", pd.Timestamp("2025-01-01").date(),
                       "HSBC", "DEBIT", "internal"]], columns=cols)
    e = pd.DataFrame([["T1", Decimal("100.50"), "EUR", pd.Timestamp("2025-01-02").date(),
                       "HSBC", "DEBIT", "external"]], columns=cols)
    r = match_v2(i, e, amount_tolerance=1.0, day_tolerance=2)
    assert r.loc[0, "status"] == MATCHED_TOL, r.to_dict("records")
    print("self-test: 0.50 off + 1 day late ->", r.loc[0, "status"], "OK")


if __name__ == "__main__":
    from src.parsers.csv_adapter import load_csv
    from src.parsers.cleaning import clean

    cfg = load_config("config.yaml")
    internal = clean(load_csv("data/internal.csv", "internal"))
    external = clean(load_csv("data/external.csv", "external"))

    res = match_v2(internal, external, **cfg)

    print("config:", cfg)
    print("\nstatus:")
    print(res["status"].value_counts().to_string())
    print("\nreason:")
    print(res["reason"].value_counts(dropna=False).to_string())

    truth = pd.read_csv("data/ground_truth.csv")
    chk = res.merge(truth, on="txn_id")
    chk["v2_says_match"] = chk["status"].isin([MATCHED, MATCHED_TOL])
    print("\nv2 verdict vs truth:")
    print(pd.crosstab(chk["expected_status"], chk["v2_says_match"]).to_string())

    print()
    _self_test()