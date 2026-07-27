"""Tests for risk_rules.py.

Real data only fires structuring (and a little velocity); round_amount never
fires on continuous amounts, and the fire/no-fire boundaries are exactly where a
threshold bug would hide. So every rule is pinned with a crafted ledger: it fires
just over the line and stays silent just under it.
"""
from decimal import Decimal
import datetime as dt
import pandas as pd

from src.recon.risk_rules import (structuring, velocity, round_amount, run_rules,
                                   false_positive_rates, STRUCTURING, VELOCITY,
                                   ROUND_AMOUNT)

COLS = ["txn_id", "amount", "currency", "value_date", "counterparty", "direction", "source"]
DAY = dt.date(2025, 1, 1)


def _ledger(rows):
    """rows: list of dicts (amount required; counterparty/value_date optional)."""
    recs = []
    for i, r in enumerate(rows):
        recs.append({"txn_id": r.get("txn_id", f"T{i:04d}"),
                     "amount": Decimal(str(r["amount"])), "currency": "EUR",
                     "value_date": r.get("value_date", DAY),
                     "counterparty": r.get("counterparty", "HSBC"),
                     "direction": "DEBIT", "source": "internal"})
    return pd.DataFrame(recs, columns=COLS)


# --- structuring ----------------------------------------------------------
def test_structuring_fires_on_cluster_just_below_threshold():
    led = _ledger([{"amount": "9500"}, {"amount": "9600"}, {"amount": "9700"}])  # 3 near-threshold, same cp/day
    out = structuring(led, structuring_threshold=10_000, structuring_band=0.90, structuring_min_count=3)
    assert len(out) == 3
    assert set(out["rule"]) == {STRUCTURING}
    assert set(out["severity"]) == {"HIGH"}


def test_structuring_silent_below_min_count():
    led = _ledger([{"amount": "9500"}, {"amount": "9600"}])                      # only 2 -> below k=3
    assert structuring(led, structuring_min_count=3).empty


def test_structuring_ignores_amounts_outside_the_band():
    led = _ledger([{"amount": "8000"}, {"amount": "8500"}, {"amount": "8900"}])  # below 0.9*10000
    assert structuring(led).empty


def test_structuring_does_not_cluster_across_days():
    led = _ledger([{"amount": "9500", "value_date": dt.date(2025, 1, 1)},
                   {"amount": "9500", "value_date": dt.date(2025, 1, 2)},
                   {"amount": "9500", "value_date": dt.date(2025, 1, 3)}])       # 1 per day
    assert structuring(led, structuring_min_count=3).empty


# --- velocity -------------------------------------------------------------
def test_velocity_fires_above_daily_cap():
    led = _ledger([{"amount": "100"}] * 6)                                       # 6 txns same cp/day
    out = velocity(led, velocity_max_per_day=5)
    assert len(out) == 6
    assert set(out["severity"]) == {"MEDIUM"}


def test_velocity_silent_at_cap():
    led = _ledger([{"amount": "100"}] * 5)
    assert velocity(led, velocity_max_per_day=5).empty


# --- round amount ---------------------------------------------------------
def test_round_amount_fires_on_large_round_multiple():
    led = _ledger([{"amount": "12000"}])
    out = round_amount(led, round_multiple=1_000, round_min_amount=10_000)
    assert len(out) == 1
    assert out.loc[0, "rule"] == ROUND_AMOUNT
    assert out.loc[0, "severity"] == "LOW"


def test_round_amount_ignores_non_round():
    led = _ledger([{"amount": "12345.67"}])
    assert round_amount(led, round_multiple=1_000, round_min_amount=10_000).empty


def test_round_amount_ignores_small_round_numbers():
    led = _ledger([{"amount": "9000"}])                                          # round but below the size floor
    assert round_amount(led, round_multiple=1_000, round_min_amount=10_000).empty


# --- orchestration + scoring ---------------------------------------------
def test_run_rules_combines_every_rule():
    led = _ledger(
        [{"amount": "9500"}, {"amount": "9600"}, {"amount": "9700"}]             # structuring (also feeds velocity)
        + [{"amount": "12000"}]                                                  # round_amount
        + [{"amount": "100"}] * 3)                                               # pad the day for velocity
    out = run_rules(led, structuring_threshold=10_000, structuring_band=0.90,
                    structuring_min_count=3, velocity_max_per_day=5,
                    round_multiple=1_000, round_min_amount=10_000)
    assert {STRUCTURING, VELOCITY, ROUND_AMOUNT} <= set(out["rule"])


def test_false_positive_rate_is_flagged_over_total():
    led = _ledger([{"amount": "9500"}, {"amount": "9600"}, {"amount": "9700"}])
    out = structuring(led, structuring_min_count=3)
    fp = false_positive_rates(out, n_transactions=30).set_index("rule")
    assert fp.loc[STRUCTURING, "alerts"] == 3
    assert fp.loc[STRUCTURING, "fp_rate"] == 0.1                                 # 3 / 30


def test_empty_ledger_yields_no_alerts():
    empty = _ledger([])
    assert run_rules(empty).empty
    assert false_positive_rates(run_rules(empty), n_transactions=0).shape[0] == 3   # rows exist, zeros


if __name__ == "__main__":
    import pytest
    raise SystemExit(pytest.main([__file__, "-v"]))