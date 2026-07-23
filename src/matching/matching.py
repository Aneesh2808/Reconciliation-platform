"""Matching engine — v1: EXACT.

Pair on txn_id, then judge on amount only. Deliberately naive: v2 adds date
tolerance, v3 adds fuzzy counterparty. Committing the stages separately keeps
the git history readable.

Pairing is a JOIN, not a loop — an outer merge gives us both directions
(internal-only and external-only) in one vectorized pass.
"""

from __future__ import annotations
import pandas as pd

MATCHED = "MATCHED"
BREAK = "BREAK"

RESULT_COLS = ["txn_id", "status", "reason"]


def _pair(internal: pd.DataFrame, external: pd.DataFrame) -> pd.DataFrame:
    """Outer-merge the two feeds on txn_id.

    indicator=True  -> tells us which side each row came from
    validate='1:1'  -> blows up loudly if either feed has duplicate txn_ids,
                       instead of silently fanning out into extra rows
    """
    return internal.merge(
        external,
        on="txn_id",
        how="outer",
        suffixes=("_int", "_ext"),
        indicator=True,
        validate="one_to_one",
    )


def match_v1(internal: pd.DataFrame, external: pd.DataFrame) -> pd.DataFrame:
    """v1 — exact: same txn_id AND identical amount => MATCHED, else BREAK."""
    m = _pair(internal, external)

    in_both = m["_merge"] == "both"
    amount_equal = in_both & (m["amount_int"] == m["amount_ext"])

    m["status"] = BREAK
    m.loc[amount_equal, "status"] = MATCHED

    m["reason"] = None
    m.loc[m["_merge"] == "left_only", "reason"] = "missing_external"
    m.loc[m["_merge"] == "right_only", "reason"] = "missing_internal"
    m.loc[in_both & ~amount_equal, "reason"] = "amount_mismatch"

    return m[RESULT_COLS].copy()


if __name__ == "__main__":
    from src.parsers.csv_adapter import load_csv
    from src.parsers.cleaning import clean

    internal = clean(load_csv("data/internal.csv", "internal"))
    external = clean(load_csv("data/external.csv", "external"))

    res = match_v1(internal, external)

    print("rows judged:", len(res), " (10000 internal + 100 external-only)")
    print("\nstatus:")
    print(res["status"].value_counts().to_string())
    print("\nreason:")
    print(res["reason"].value_counts(dropna=False).to_string())

    # where does v1 stand vs the answer key?
    truth = pd.read_csv("data/ground_truth.csv")
    chk = res.merge(truth, on="txn_id")
    chk["v1_says_match"] = chk["status"] == MATCHED
    print("\nv1 verdict vs truth:")
    print(pd.crosstab(chk["expected_status"], chk["v1_says_match"]).to_string())