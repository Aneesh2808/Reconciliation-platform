"""Matching engine — v3: FUZZY COUNTERPARTY (final stage).

v1 judged amount. v2 added date tolerance. v3 adds the last dimension: the
counterparty name, compared with rapidfuzz instead of ==, so 'HSBC' vs
'HSBC BANK PLC' is still a match while 'HSBC' vs 'HSBC CHASE' is a break.

    exact         -> MATCHED       amount, date and name all identical
    tolerant      -> MATCHED_TOL   |Δamt| <= tol, |Δdays| <= tol, name >= threshold
    otherwise     -> BREAK         reason names every dimension that failed

Scorer choice matters more than the threshold: token_sort_ratio scores the
'... CHASE' breaks at 57-81 (correctly below 85), while partial_ratio would
score every one of them 100 and swallow the lot.
"""
from __future__ import annotations
from decimal import Decimal
import numpy as np
import pandas as pd
import yaml
from rapidfuzz import fuzz

MATCHED = "MATCHED"
MATCHED_TOL = "MATCHED_TOL"
BREAK = "BREAK"

RESULT_COLS = ["txn_id", "status", "reason",
               "amount_diff", "days_diff", "name_score"]


def load_config(path: str = "config.yaml") -> dict:
    with open(path) as fh:
        return yaml.safe_load(fh)["matching"]


def _pair(internal: pd.DataFrame, external: pd.DataFrame) -> pd.DataFrame:
    """Outer-merge on txn_id. indicator -> which side; validate -> no silent fan-out."""
    return internal.merge(external, on="txn_id", how="outer",
                          suffixes=("_int", "_ext"),
                          indicator=True, validate="one_to_one")


def _name_scores(left: pd.Series, right: pd.Series) -> pd.Series:
    """Similarity 0-100 per pair.

    Cheap check first: identical strings are 100 by definition, so only the
    disagreeing minority is sent to the fuzzy scorer (~150 rows, not ~10k).
    """
    scores = pd.Series(np.nan, index=left.index, dtype="float64")
    same = left.fillna("") == right.fillna("")
    scores[same] = 100.0
    diff = ~same
    if diff.any():
        scores[diff] = [fuzz.token_sort_ratio(a or "", b or "")
                        for a, b in zip(left[diff], right[diff])]
    return scores


def match(internal: pd.DataFrame, external: pd.DataFrame,
          amount_tolerance=1.0, day_tolerance=2, name_threshold=85) -> pd.DataFrame:
    amt_tol = Decimal(str(amount_tolerance))       # exact band, no float in the money path
    day_tol = int(day_tolerance)

    m = _pair(internal, external)
    paired = m["_merge"] == "both"
    sub = m.loc[paired]

    amount_diff = (sub["amount_int"] - sub["amount_ext"]).map(abs)
    days_diff = (pd.to_datetime(sub["value_date_ext"], errors="coerce")
                 - pd.to_datetime(sub["value_date_int"], errors="coerce")).dt.days.abs()
    name_score = _name_scores(sub["counterparty_int"], sub["counterparty_ext"])

    m["amount_diff"] = amount_diff                 # unpaired rows -> NaN
    m["days_diff"] = days_diff
    m["name_score"] = name_score

    def full(mask):                                # subset mask -> full-frame boolean
        return mask.reindex(m.index, fill_value=False)

    amt_ok = full(amount_diff <= amt_tol)
    day_ok = full(days_diff <= day_tol)
    name_ok = full(name_score >= name_threshold)
    exact = full((amount_diff == 0) & (days_diff == 0) & (name_score == 100))
    within = paired & amt_ok & day_ok & name_ok & ~exact

    m["status"] = BREAK
    m.loc[exact, "status"] = MATCHED
    m.loc[within, "status"] = MATCHED_TOL

    # reason lists every dimension that failed: 'amount_break', 'date_break+name_break', ...
    broke = paired & (m["status"] == BREAK)
    reason = (pd.Series(np.where(broke & ~amt_ok, "amount_break+", ""), index=m.index)
              + np.where(broke & ~day_ok, "date_break+", "")
              + np.where(broke & ~name_ok, "name_break+", ""))
    reason = reason.str.rstrip("+").replace("", None)
    reason[m["_merge"] == "left_only"] = "missing_external"
    reason[m["_merge"] == "right_only"] = "missing_internal"
    m["reason"] = reason

    return m[RESULT_COLS].copy()


if __name__ == "__main__":
    from src.parsers.csv_adapter import load_csv
    from src.parsers.cleaning import clean

    cfg = load_config("config.yaml")
    internal = clean(load_csv("data/internal.csv", "internal"))
    external = clean(load_csv("data/external.csv", "external"))

    res = match(internal, external, **cfg)

    print("config:", cfg)
    print("\nstatus:")
    print(res["status"].value_counts().to_string())
    print("\nreason:")
    print(res["reason"].value_counts(dropna=False).to_string())

    truth = pd.read_csv("data/ground_truth.csv")
    chk = res.merge(truth, on="txn_id")
    chk["says_break"] = chk["status"] == BREAK
    print("\nv3 verdict vs truth:")
    print(pd.crosstab(chk["expected_status"], chk["says_break"]).to_string())