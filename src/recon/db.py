"""DB layer — persist one reconciliation run to SQL, idempotently.

Matching and classification produce DataFrames that live in memory and vanish
on exit. This is where a run becomes durable: an audit trail an accountant can
point at, and the single source the dashboard reads from.

sql/schema.sql is the canonical DDL (docker-compose init + the Postgres target).
This module MIRRORS it in SQLAlchemy Core so the SQLite dev fallback and the
Postgres target share one runtime shape. Keep the two in step: a column added to
the schema is a column added here (emit_ddl below prints the Core version so you
can diff it against the canonical file).

Three decisions carry the design:

  Idempotent by content.  Every run is fingerprinted by its inputs + the config
  that drove them (compute_run_key). Re-running the *same* reconciliation finds
  the existing run_key and REPLACES that run's rows instead of appending, so the
  tables do not grow — the Phase-4 "done when". A *different* input (tomorrow's
  feed, a changed tolerance) mints a new run_id, so the audit trail still
  accumulates. One load = one transaction: a mid-load crash rolls back whole.
  (FKs are ON DELETE CASCADE, so dropping a run also drops its children — the
  loader deletes children explicitly on replace, cascade is the safety net.)

  Exact money to the database.  Amounts are Decimal everywhere upstream so cents
  never drift through float; SQLite has no numeric type and would undo that.
  ExactNumeric stores Decimal as text on SQLite (real NUMERIC on Postgres), so
  EUR32007.40 round-trips as Decimal('32007.40'), not 32007.39999999.

  The run row carries its own summary.  runs.n_transactions / n_breaks are
  denormalized counts written at load time, so "how big was each run" needs no
  GROUP BY. transactions.status records the per-row match verdict
  (MATCHED / MATCHED_TOL / BREAK) taken from the matcher's results frame.

Schema note: the guide's breaks sketch has no severity column, but the finished
classifier computes one (materiality + ageing). Dropping it on load would bin
signal the dashboard wants, so breaks carries severity. alerts is created empty
— Phase 5 (risk_rules) fills it via load_run(..., alerts_df=...); no wiring
changes when it lands.
"""
from __future__ import annotations
import datetime as dt
import hashlib
import json
from decimal import Decimal

import pandas as pd
import yaml
from sqlalchemy import (BigInteger, Column, Date, DateTime, ForeignKey, Index,
                        Integer, MetaData, Numeric, String, Table, Text,
                        create_engine, delete, func, insert, select, text, update)
from sqlalchemy.types import TypeDecorator


# --- exact money ----------------------------------------------------------
class ExactNumeric(TypeDecorator):
    """Decimal that survives SQLite. Text on SQLite, NUMERIC(18,2) on Postgres.

    Plain Numeric round-trips money through float on SQLite (no native decimal),
    reintroducing exactly the cent drift cleaning.py works to remove. On Postgres
    the real NUMERIC is used, so this only bites the dev fallback.
    """
    impl = Numeric(18, 2)
    cache_ok = True

    def load_dialect_impl(self, dialect):
        if dialect.name == "sqlite":
            return dialect.type_descriptor(String)
        return dialect.type_descriptor(Numeric(18, 2))

    def process_bind_param(self, value, dialect):        # Python -> DB
        if value is None:
            return None
        if not isinstance(value, Decimal):
            value = Decimal(str(value))
        return str(value) if dialect.name == "sqlite" else value

    def process_result_value(self, value, dialect):      # DB -> Python
        if value is None:
            return None
        return value if isinstance(value, Decimal) else Decimal(str(value))


# --- schema: mirrors sql/schema.sql, portable SQLite <-> Postgres ---------
metadata = MetaData()

# BIGINT on Postgres, INTEGER on SQLite. SQLite only auto-increments a column
# typed exactly INTEGER PRIMARY KEY (the rowid alias); a BIGINT one stays NULL.
BigInt = BigInteger().with_variant(Integer(), "sqlite")


def _fk(nullable=False):
    return Column("run_id", BigInt, ForeignKey("runs.run_id", ondelete="CASCADE"),
                  nullable=nullable)


runs = Table(
    "runs", metadata,
    Column("run_id", BigInt, primary_key=True, autoincrement=True),
    Column("run_key", Text, nullable=False, unique=True),    # deterministic: replays collide here
    Column("created_at", DateTime, nullable=False, server_default=func.now()),
    Column("n_transactions", Integer, nullable=False, server_default=text("0")),
    Column("n_breaks", Integer, nullable=False, server_default=text("0")),
)

transactions = Table(
    "transactions", metadata,
    Column("id", BigInt, primary_key=True, autoincrement=True),
    _fk(),
    Column("txn_id", Text, nullable=False),
    Column("amount", ExactNumeric),                          # NUMERIC, never float: exact money
    Column("currency", Text),
    Column("value_date", Date),
    Column("counterparty", Text),
    Column("direction", Text),
    Column("source", Text),                                  # internal | external
    Column("status", Text),                                  # MATCHED | MATCHED_TOL | BREAK
)

breaks = Table(
    "breaks", metadata,
    Column("id", BigInt, primary_key=True, autoincrement=True),
    _fk(),
    Column("txn_id", Text, nullable=False),
    Column("break_type", Text),                              # settlement_lag | fx_rounding | ...
    Column("cash_or_stock", Text),                           # CASH | STOCK
    Column("amount_diff", ExactNumeric),
    Column("days_diff", Integer),
    Column("severity", Text),                                # LOW | MEDIUM | HIGH
    Column("status", Text, nullable=False, server_default=text("'OPEN'")),
    Column("created_at", DateTime, nullable=False, server_default=func.now()),
)

alerts = Table(
    "alerts", metadata,
    Column("id", BigInt, primary_key=True, autoincrement=True),
    _fk(),
    Column("txn_id", Text, nullable=False),
    Column("rule", Text),                                    # structuring | velocity | round_amount
    Column("severity", Text),
    Column("message", Text),
    Column("created_at", DateTime, nullable=False, server_default=func.now()),
)

# every table is filtered by run_id constantly; breaks + alerts also by triage fields
Index("idx_transactions_run", transactions.c.run_id)
Index("idx_breaks_run", breaks.c.run_id)
Index("idx_breaks_severity", breaks.c.severity)
Index("idx_breaks_status", breaks.c.status)
Index("idx_alerts_run", alerts.c.run_id)
Index("idx_alerts_rule", alerts.c.rule)

# which DataFrame columns feed which table (order-independent, extras dropped)
_TXN_COLS = ["txn_id", "amount", "currency", "value_date", "counterparty",
             "direction", "source", "status"]
_BREAK_COLS = ["txn_id", "break_type", "cash_or_stock", "amount_diff", "days_diff",
               "severity", "status", "created_at"]
_ALERT_COLS = ["txn_id", "rule", "severity", "message"]


# --- engine / config ------------------------------------------------------
def load_db_config(path: str = "config.yaml") -> dict:
    with open(path) as fh:
        return yaml.safe_load(fh)["database"]


def get_engine(url: str | None = None, path: str = "config.yaml"):
    """Engine from config.yaml's database.url — the ONE line that changes for Postgres."""
    url = url or load_db_config(path)["url"]
    return create_engine(url)


def init_db(engine) -> None:
    """Create the four tables + indexes if absent. Idempotent (checkfirst=True)."""
    metadata.create_all(engine)


# --- idempotency key ------------------------------------------------------
def compute_run_key(internal: pd.DataFrame, external: pd.DataFrame,
                    config: dict | None = None) -> str:
    """Fingerprint the inputs so identical reruns collapse onto one run.

    Frames are sorted by txn_id before hashing: a statement isn't in ledger
    order, and the run is the same regardless of row order. Config is folded in
    so a changed tolerance is honestly a new run, not a silent overwrite.
    """
    h = hashlib.sha256()
    for name, df in (("internal", internal), ("external", external)):
        h.update(name.encode())
        h.update(df.sort_values("txn_id").to_csv(index=False).encode())
    if config:
        h.update(json.dumps(config, sort_keys=True, default=str).encode())
    return h.hexdigest()[:16]


# --- row shaping ----------------------------------------------------------
def _na(v):
    """pandas NaN/NaT -> SQL NULL, everything else untouched (Decimal/date safe)."""
    try:
        return None if pd.isna(v) else v
    except (TypeError, ValueError):
        return v


def _records(df: pd.DataFrame, columns: list[str], run_id: int) -> list[dict]:
    """DataFrame -> list of insert dicts, stamped with run_id, NaN/NaT -> None."""
    out = []
    for row in df[columns].to_dict("records"):
        rec = {k: _na(v) for k, v in row.items()}
        if "days_diff" in rec and rec["days_diff"] is not None:
            rec["days_diff"] = int(rec["days_diff"])       # float64 (had NaN) -> int for INT column
        rec["run_id"] = run_id
        out.append(rec)
    return out


def _insert(conn, table: Table, records: list[dict]) -> None:
    if records:                                            # executemany; skip empty (SQLA rejects [])
        conn.execute(insert(table), records)


# --- the load -------------------------------------------------------------
def load_run(engine,
             internal: pd.DataFrame,
             external: pd.DataFrame,
             breaks_df: pd.DataFrame,
             results: pd.DataFrame | None = None,
             alerts_df: pd.DataFrame | None = None,
             run_key: str | None = None,
             config: dict | None = None,
             run_date: dt.date | None = None) -> int:
    """Persist one reconciliation run. Returns its run_id.

    transactions holds every processed row (both feeds); each gets its match
    verdict from `results` (MATCHED / MATCHED_TOL / BREAK) — omit results and
    status stays NULL. runs.n_transactions / n_breaks are written on the run row.

    Idempotent: a run whose run_key already exists has its child rows replaced
    (deleted + reinserted) under the SAME run_id, so the tables do not grow. New
    inputs get a fresh run_id. All writes share one transaction.
    """
    run_key = run_key or compute_run_key(internal, external, config)
    run_date = run_date or dt.date.today()

    txns = pd.concat([internal, external], ignore_index=True).copy()
    if results is not None:                                # attach per-row match verdict by txn_id
        status_by_id = results.drop_duplicates("txn_id").set_index("txn_id")["status"]
        txns["status"] = txns["txn_id"].map(status_by_id)
    else:
        txns["status"] = None

    n_txn, n_brk = len(txns), len(breaks_df)

    with engine.begin() as conn:                          # begin() = transaction (commit/rollback auto)
        run_id = conn.execute(
            select(runs.c.run_id).where(runs.c.run_key == run_key)
        ).scalar()

        if run_id is not None:                            # seen before -> refresh counts, replace rows
            conn.execute(update(runs).where(runs.c.run_id == run_id)
                         .values(n_transactions=n_txn, n_breaks=n_brk))
            for tbl in (transactions, breaks, alerts):
                conn.execute(delete(tbl).where(tbl.c.run_id == run_id))
        else:                                             # new run -> mint a run_id
            run_id = conn.execute(
                insert(runs).values(run_key=run_key, n_transactions=n_txn, n_breaks=n_brk)
            ).inserted_primary_key[0]

        _insert(conn, transactions, _records(txns, _TXN_COLS, run_id))
        _insert(conn, breaks, _records(breaks_df, _BREAK_COLS, run_id))
        if alerts_df is not None and not alerts_df.empty:
            _insert(conn, alerts, _records(alerts_df, _ALERT_COLS, run_id))

    return run_id


# --- read-back (dashboard / evaluation lean on these) ---------------------
def table_counts(engine) -> dict:
    with engine.connect() as conn:
        return {t.name: conn.execute(select(func.count()).select_from(t)).scalar()
                for t in (runs, transactions, breaks, alerts)}


def read_table(engine, table: Table, run_id: int | None = None) -> pd.DataFrame:
    """One table back as a DataFrame (Decimals intact), optionally for one run."""
    stmt = select(table)
    if run_id is not None:
        stmt = stmt.where(table.c.run_id == run_id)
    with engine.connect() as conn:
        rows = conn.execute(stmt).mappings().all()
    return pd.DataFrame(rows)


# --- diff the Core mirror against the canonical sql/schema.sql -------------
def emit_ddl(dialect: str = "postgresql", drop: bool = True) -> str:
    """Full DDL (DROP + CREATE + indexes) from the metadata, for eyeballing parity.

    sql/schema.sql is hand-canonical; this just lets you confirm the Core mirror
    matches it (or regenerate the SQLite dev variant). Writes nothing by itself.
    """
    from sqlalchemy.schema import CreateIndex, CreateTable
    from sqlalchemy.dialects import postgresql, sqlite
    d = {"postgresql": postgresql, "sqlite": sqlite}[dialect].dialect()
    parts = []
    if drop:
        parts += [f"DROP TABLE IF EXISTS {t.name};" for t in reversed(metadata.sorted_tables)]
        parts.append("")
    for t in metadata.sorted_tables:
        parts.append(str(CreateTable(t).compile(dialect=d)).strip() + ";")
        for idx in sorted(t.indexes, key=lambda i: i.name):
            parts.append(str(CreateIndex(idx).compile(dialect=d)).strip() + ";")
        parts.append("")
    return "\n".join(parts).strip() + "\n"


if __name__ == "__main__":
    # Proves the Phase-4 "done when": running the pipeline twice leaves the same
    # number of rows, tagged by run_id. Run this file twice back-to-back and the
    # counts (and the run_id) do not move.
    from src.parsers.csv_adapter import load_csv
    from src.parsers.cleaning import clean
    from src.matching.matching import match, load_config
    from src.recon.classifier import classify, load_classification_config

    cfg = load_config("config.yaml")
    ccfg = load_classification_config("config.yaml")

    internal = clean(load_csv("data/internal.csv", "internal"))
    external = clean(load_csv("data/external.csv", "external"))
    results = match(internal, external, **cfg)
    breaks_df = classify(results, internal, external, **ccfg)

    engine = get_engine()
    init_db(engine)

    run_cfg = {"matching": cfg, "classification": ccfg}   # config change -> new run
    run_id = load_run(engine, internal, external, breaks_df, results=results, config=run_cfg)

    print("db url        :", load_db_config("config.yaml")["url"])
    print("run_id        :", run_id)
    print("row counts    :", table_counts(engine))
    run_row = read_table(engine, runs, run_id).iloc[0]
    print("run summary   : n_transactions =", run_row["n_transactions"],
          "| n_breaks =", run_row["n_breaks"])
    print("txn status mix:", read_table(engine, transactions, run_id)["status"]
          .value_counts().to_dict())

    # exact-money proof: a known amount comes back as Decimal, not float
    txn_rows = read_table(engine, transactions, run_id)
    row = txn_rows[(txn_rows["txn_id"] == "TX000000") &
                   (txn_rows["source"] == "internal")].iloc[0]
    print("TX000000 amt  :", repr(row["amount"]), "->", type(row["amount"]).__name__)