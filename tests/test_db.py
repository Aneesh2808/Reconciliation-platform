"""Tests for db.py.

The pipeline smoke test proves the happy path once; these pin the invariants
that would rot silently: that an identical rerun REPLACES rather than appends,
that a genuinely different run still accumulates (the audit trail), that money
survives the SQLite round trip as Decimal, and that NaN/NaT land as SQL NULL.
Each test runs against its own throwaway SQLite file (tmp_path) — no shared state.
"""
import os
from decimal import Decimal
import datetime as dt
import pandas as pd
import pytest

from src.recon.db import (get_engine, init_db, load_run, table_counts, read_table,
                    compute_run_key, metadata, runs as runs_tbl,
                    transactions as txn_tbl, breaks as break_tbl)

RUN_DATE = dt.date(2025, 1, 31)


@pytest.fixture
def engine(tmp_path):
    # Default: a throwaway SQLite file (fast, isolated). Set RECON_TEST_DB_URL to
    # run the identical suite against a real backend.
    #
    # WARNING: this fixture DROPS AND RECREATES every table on each test. Point
    # RECON_TEST_DB_URL at a DEDICATED test database, never your real one:
    #   createdb recon_test
    #   RECON_TEST_DB_URL=postgresql+psycopg2://recon:recon@localhost/recon_test pytest
    url = os.environ.get("RECON_TEST_DB_URL")
    if url:
        eng = get_engine(url=url)
        metadata.drop_all(eng)                            # isolation on a shared server
        metadata.create_all(eng)
        return eng
    eng = get_engine(url=f"sqlite:///{tmp_path / 'test.db'}")
    init_db(eng)
    return eng


def _feeds(txn_id="T1", amount="1000.00"):
    row = {"txn_id": txn_id, "amount": Decimal(amount), "currency": "EUR",
           "value_date": dt.date(2025, 1, 1), "counterparty": "HSBC",
           "direction": "DEBIT", "source": "internal"}
    internal = pd.DataFrame([row])
    external = pd.DataFrame([{**row, "source": "external"}])
    return internal, external


def _breaks(txn_id="T1", amount_diff=Decimal("5.00"), days_diff=None, severity="HIGH"):
    return pd.DataFrame([{"txn_id": txn_id, "break_type": "amount_mismatch",
                          "cash_or_stock": "CASH", "amount_diff": amount_diff,
                          "days_diff": days_diff, "severity": severity,
                          "status": "OPEN", "created_at": RUN_DATE}])


def _results(txn_id="T1", status="BREAK"):
    return pd.DataFrame([{"txn_id": txn_id, "status": status, "reason": "amount_break",
                          "amount_diff": Decimal("5.00"), "days_diff": None,
                          "name_score": 100.0}])


def test_reload_same_run_key_is_idempotent(engine):
    internal, external = _feeds()
    b = _breaks()
    first = load_run(engine, internal, external, b, run_key="k1", run_date=RUN_DATE)
    counts_after_first = table_counts(engine)
    second = load_run(engine, internal, external, b, run_key="k1", run_date=RUN_DATE)

    assert first == second                                # same run reused, not a new id
    assert table_counts(engine) == counts_after_first     # tables did not grow
    assert table_counts(engine)["runs"] == 1


def test_different_run_key_appends_a_new_run(engine):
    internal, external = _feeds()
    b = _breaks()
    r1 = load_run(engine, internal, external, b, run_key="k1", run_date=RUN_DATE)
    r2 = load_run(engine, internal, external, b, run_key="k2", run_date=RUN_DATE)

    assert r1 != r2                                       # audit trail keeps both runs
    counts = table_counts(engine)
    assert counts["runs"] == 2
    assert counts["transactions"] == 4                    # 2 rows per run (internal + external)
    assert counts["breaks"] == 2


def test_content_hash_collapses_identical_reruns(engine):
    # no explicit run_key -> compute_run_key must be deterministic for equal inputs
    internal, external = _feeds()
    b = _breaks()
    r1 = load_run(engine, internal, external, b, run_date=RUN_DATE)
    r2 = load_run(engine, internal, external, b, run_date=RUN_DATE)
    assert r1 == r2
    assert table_counts(engine)["runs"] == 1


def test_row_order_does_not_change_the_key():
    # a statement isn't in ledger order; a reordered feed is the same run
    internal, external = _feeds()
    ext_shuffled = external.iloc[::-1].reset_index(drop=True)
    assert compute_run_key(internal, external) == compute_run_key(internal, ext_shuffled)


def test_changed_config_is_a_new_run(engine):
    internal, external = _feeds()
    b = _breaks()
    r1 = load_run(engine, internal, external, b, config={"amount_tolerance": 1.0}, run_date=RUN_DATE)
    r2 = load_run(engine, internal, external, b, config={"amount_tolerance": 5.0}, run_date=RUN_DATE)
    assert r1 != r2                                       # same data, different threshold -> distinct run
    assert table_counts(engine)["runs"] == 2


def test_amount_round_trips_as_decimal(engine):
    internal, external = _feeds(amount="32007.40")
    run_id = load_run(engine, internal, external, _breaks(), run_key="k1", run_date=RUN_DATE)
    got = read_table(engine, txn_tbl, run_id).iloc[0]["amount"]
    assert isinstance(got, Decimal)                       # not float
    assert got == Decimal("32007.40")


def test_nan_and_nat_persist_as_null(engine):
    internal, external = _feeds()
    # missing_* breaks carry no amount_diff / days_diff
    b = _breaks(amount_diff=pd.NA, days_diff=pd.NA)
    run_id = load_run(engine, internal, external, b, run_key="k1", run_date=RUN_DATE)
    row = read_table(engine, break_tbl, run_id).iloc[0]
    assert row["amount_diff"] is None
    assert row["days_diff"] is None


def test_days_diff_stored_as_int(engine):
    internal, external = _feeds()
    b = _breaks(days_diff=5.0)                             # float64 (a column that had NaN)
    run_id = load_run(engine, internal, external, b, run_key="k1", run_date=RUN_DATE)
    got = read_table(engine, break_tbl, run_id).iloc[0]["days_diff"]
    assert got == 5
    assert not isinstance(got, float)


def test_transactions_carry_match_status(engine):
    internal, external = _feeds()
    run_id = load_run(engine, internal, external, _breaks(),
                      results=_results(status="BREAK"), run_key="k1", run_date=RUN_DATE)
    statuses = set(read_table(engine, txn_tbl, run_id)["status"])
    assert statuses == {"BREAK"}                           # both source rows tagged with the verdict


def test_run_row_records_summary_counts(engine):
    internal, external = _feeds()
    load_run(engine, internal, external, _breaks(), run_key="k1", run_date=RUN_DATE)
    run_row = read_table(engine, runs_tbl).iloc[0]
    assert run_row["n_transactions"] == 2                  # internal + external
    assert run_row["n_breaks"] == 1


def test_empty_alerts_frame_is_fine(engine):
    internal, external = _feeds()
    run_id = load_run(engine, internal, external, _breaks(), alerts_df=None, run_key="k1")
    assert table_counts(engine)["alerts"] == 0
    assert run_id == 1


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-v"]))