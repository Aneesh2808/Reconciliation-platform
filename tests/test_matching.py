"""Tests for matching.py (v3).

The scorer proves the engine on the whole feed; these pin the decision
boundaries a threshold bug would slip through — exact vs tolerance vs break on
each of the three dimensions, plus the edges the guide calls out: tie amounts,
empty inputs, currency mismatch. Fuzzy scores are real token_sort_ratio values
(JP MORGAN/JPMORGAN=94 clears 85; HSBC/HSBC CHASE=57 does not).
"""
from decimal import Decimal
import datetime as dt
import pandas as pd

from src.matching.matching import match, MATCHED, MATCHED_TOL, BREAK

DAY = dt.date(2025, 1, 1)
COLS = ["txn_id", "amount", "currency", "value_date", "counterparty", "direction", "source"]


def _row(txn_id="T1", amount="1000.00", currency="EUR", value_date=DAY, counterparty="HSBC"):
    return {"txn_id": txn_id, "amount": Decimal(amount), "currency": currency,
            "value_date": value_date, "counterparty": counterparty,
            "direction": "DEBIT", "source": "internal"}


def _int(rows):
    return pd.DataFrame([{**r, "source": "internal"} for r in rows], columns=COLS)


def _ext(rows):
    return pd.DataFrame([{**r, "source": "external"} for r in rows], columns=COLS)


def _one(internal, external, **kw):
    kw.setdefault("amount_tolerance", 1.0)
    kw.setdefault("day_tolerance", 2)
    kw.setdefault("name_threshold", 85)
    return match(internal, external, **kw).iloc[0]


# --- clean verdicts -------------------------------------------------------
def test_identical_rows_match_exactly():
    r = _one(_int([_row()]), _ext([_row()]))
    assert r["status"] == MATCHED
    assert pd.isna(r["reason"])


def test_amount_within_tolerance_is_matched_tol():
    r = _one(_int([_row(amount="1000.00")]), _ext([_row(amount="1000.50")]))  # diff 0.50 <= 1.0
    assert r["status"] == MATCHED_TOL


def test_date_within_tolerance_is_matched_tol():
    r = _one(_int([_row()]), _ext([_row(value_date=dt.date(2025, 1, 3))]))    # +2 days <= 2
    assert r["status"] == MATCHED_TOL


def test_fuzzy_name_above_threshold_is_matched_tol():
    r = _one(_int([_row(counterparty="JP MORGAN")]),
             _ext([_row(counterparty="JPMORGAN")]))                           # score 94 >= 85
    assert r["status"] == MATCHED_TOL


# --- breaks ---------------------------------------------------------------
def test_amount_beyond_tolerance_breaks():
    r = _one(_int([_row(amount="1000.00")]), _ext([_row(amount="1050.00")]))  # diff 50 > 1.0
    assert r["status"] == BREAK
    assert "amount_break" in r["reason"]


def test_date_beyond_tolerance_breaks():
    r = _one(_int([_row()]), _ext([_row(value_date=dt.date(2025, 1, 6))]))    # +5 days > 2
    assert r["status"] == BREAK
    assert "date_break" in r["reason"]


def test_name_below_threshold_breaks():
    r = _one(_int([_row(counterparty="HSBC")]),
             _ext([_row(counterparty="HSBC CHASE")]))                         # score 57 < 85
    assert r["status"] == BREAK
    assert "name_break" in r["reason"]


def test_composite_break_lists_every_failed_dimension():
    r = _one(_int([_row(amount="1000.00")]),
             _ext([_row(amount="1050.00", value_date=dt.date(2025, 1, 6))]))
    assert r["status"] == BREAK
    assert "amount_break" in r["reason"] and "date_break" in r["reason"]


# --- presence -------------------------------------------------------------
def test_internal_only_is_missing_external():
    r = _one(_int([_row()]), _ext([]))
    assert r["status"] == BREAK
    assert r["reason"] == "missing_external"


def test_external_only_is_missing_internal():
    r = _one(_int([]), _ext([_row()]))
    assert r["status"] == BREAK
    assert r["reason"] == "missing_internal"


# --- edges the guide calls out -------------------------------------------
def test_tie_amounts_do_not_cross_match():
    # two txns share an amount; pairing is by txn_id, so each matches its own twin
    internal = _int([_row(txn_id="A", amount="500.00"), _row(txn_id="B", amount="500.00")])
    external = _ext([_row(txn_id="A", amount="500.00"), _row(txn_id="B", amount="500.00")])
    out = match(internal, external, amount_tolerance=1.0, day_tolerance=2, name_threshold=85)
    assert set(out["status"]) == {MATCHED}
    assert len(out) == 2


def test_empty_inputs_yield_empty_result():
    out = match(_int([]), _ext([]), amount_tolerance=1.0, day_tolerance=2, name_threshold=85)
    assert out.empty


def test_currency_mismatch_is_not_yet_detected():
    # KNOWN LIMITATION: v3 compares amount/date/name but not currency, so an
    # EUR/USD pair with equal numbers still matches. Flagged in the README under
    # "production would add: currency-aware matching". Characterised here so a
    # future currency guard turns this test red on purpose.
    r = _one(_int([_row(currency="EUR")]), _ext([_row(currency="USD")]))
    assert r["status"] == MATCHED


if __name__ == "__main__":
    import pytest
    raise SystemExit(pytest.main([__file__, "-v"]))