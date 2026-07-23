"""Tests for classifier.py.

Real data only exercises the easy paths: no diff is ever material in absolute
terms, no lag is ever stale, nothing is a security. Those branches are exactly
the ones that would rot unnoticed, so they get tested explicitly.
"""
from decimal import Decimal
import datetime as dt
import pandas as pd
import pytest

from src.recon.classifier import (classify, AMOUNT_MISMATCH, FX_ROUNDING, SETTLEMENT_LAG,
                        NAME_MISMATCH, MISSING_EXTERNAL, MISSING_INTERNAL)

RUN_DATE = dt.date(2025, 1, 31)


def _feeds(txn_id="T1", amount="1000.00", extra=None):
    row = {"txn_id": txn_id, "amount": Decimal(amount), "currency": "EUR",
           "value_date": dt.date(2025, 1, 1), "counterparty": "HSBC",
           "direction": "DEBIT", "source": "internal"}
    row.update(extra or {})
    internal = pd.DataFrame([row])
    external = internal.assign(source="external")
    return internal, external


def _result(txn_id="T1", reason="amount_break", amount_diff=None, days_diff=None):
    return pd.DataFrame([{"txn_id": txn_id, "status": "BREAK", "reason": reason,
                          "amount_diff": amount_diff, "days_diff": days_diff,
                          "name_score": 100.0}])


def _classify(results, internal, external, **kw):
    return classify(results, internal, external, run_date=RUN_DATE, **kw)


def test_tiny_relative_diff_is_fx_rounding():
    # 0.50 on 1000 = 0.05% -> below the 0.1% band
    internal, external = _feeds(amount="1000.00")
    out = _classify(_result(amount_diff=Decimal("0.50")), internal, external)
    assert out.loc[0, "break_type"] == FX_ROUNDING
    assert out.loc[0, "severity"] == "LOW"


def test_large_relative_diff_is_amount_mismatch():
    # 50 on 200 = 25% -> material
    internal, external = _feeds(amount="200.00")
    out = _classify(_result(amount_diff=Decimal("50.00")), internal, external)
    assert out.loc[0, "break_type"] == AMOUNT_MISMATCH
    assert out.loc[0, "severity"] == "HIGH"


def test_small_ratio_of_huge_amount_still_escalates():
    # 20,000 on 50,000,000 = 0.04% -> relatively noise, absolutely real money
    internal, external = _feeds(amount="50000000.00")
    out = _classify(_result(amount_diff=Decimal("20000.00")), internal, external)
    assert out.loc[0, "break_type"] == FX_ROUNDING     # relative test says noise
    assert out.loc[0, "severity"] == "HIGH"            # absolute test overrules


def test_fresh_lag_is_medium_stale_lag_is_high():
    internal, external = _feeds()
    fresh = _classify(_result(reason="date_break", days_diff=4), internal, external)
    assert fresh.loc[0, "break_type"] == SETTLEMENT_LAG
    assert fresh.loc[0, "severity"] == "MEDIUM"

    stale = _classify(_result(reason="date_break", days_diff=45), internal, external)
    assert stale.loc[0, "severity"] == "HIGH"


def test_missing_rows_are_always_high():
    internal, external = _feeds()
    for reason, expected in [("missing_external", MISSING_EXTERNAL),
                             ("missing_internal", MISSING_INTERNAL)]:
        out = _classify(_result(reason=reason), internal, external)
        assert out.loc[0, "break_type"] == expected
        assert out.loc[0, "severity"] == "HIGH"


def test_name_break_is_low():
    internal, external = _feeds()
    out = _classify(_result(reason="name_break"), internal, external)
    assert out.loc[0, "break_type"] == NAME_MISMATCH
    assert out.loc[0, "severity"] == "LOW"


def test_money_takes_priority_over_timing_in_composite_break():
    internal, external = _feeds(amount="200.00")
    out = _classify(_result(reason="amount_break+date_break",
                            amount_diff=Decimal("50.00"), days_diff=5),
                    internal, external)
    assert out.loc[0, "break_type"] == AMOUNT_MISMATCH


def test_cash_by_default_stock_when_instrument_present():
    internal, external = _feeds()
    cash = _classify(_result(amount_diff=Decimal("50.00")), internal, external)
    assert cash.loc[0, "cash_or_stock"] == "CASH"

    internal, external = _feeds(extra={"isin": "GB0002634946", "quantity": 500})
    stock = _classify(_result(amount_diff=Decimal("50.00")), internal, external)
    assert stock.loc[0, "cash_or_stock"] == "STOCK"


def test_no_breaks_returns_empty_frame_with_right_columns():
    internal, external = _feeds()
    clean_run = pd.DataFrame([{"txn_id": "T1", "status": "MATCHED", "reason": None,
                               "amount_diff": Decimal("0"), "days_diff": 0,
                               "name_score": 100.0}])
    out = _classify(clean_run, internal, external)
    assert out.empty
    assert "break_type" in out.columns


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-v"]))