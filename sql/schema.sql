-- Reconciliation warehouse — PostgreSQL schema.
--
-- Four tables, narrowing: runs -> transactions -> breaks -> alerts.
-- Idempotency lives in `runs.run_key`: a deterministic key per set of inputs.
-- Re-running the same inputs reuses the run and replaces its rows (the loader
-- deletes first), so counts stay flat. ON DELETE CASCADE makes that a one-liner:
-- delete the run, its children go with it.
--
-- This file is the canonical DDL for the Postgres target (and the docker-compose
-- init script). db.py mirrors it with SQLAlchemy Core so the SQLite fallback and
-- the Postgres target share one shape from a single runtime definition.

-- Safe to re-run: drop children before parents (FK order).
DROP TABLE IF EXISTS alerts;
DROP TABLE IF EXISTS breaks;
DROP TABLE IF EXISTS transactions;
DROP TABLE IF EXISTS runs;

-- 1. runs — one row per pipeline execution. The audit anchor.
CREATE TABLE runs (
    run_id          BIGSERIAL   PRIMARY KEY,
    run_key         TEXT        NOT NULL UNIQUE,      -- deterministic: replays collide here
    created_at      TIMESTAMP   NOT NULL DEFAULT now(),
    n_transactions  INTEGER     NOT NULL DEFAULT 0,
    n_breaks        INTEGER     NOT NULL DEFAULT 0
);

-- 2. transactions — every row processed, with its match verdict. The full grain.
CREATE TABLE transactions (
    id           BIGSERIAL      PRIMARY KEY,
    run_id       BIGINT         NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
    txn_id       TEXT           NOT NULL,
    amount       NUMERIC(18,2),                       -- NUMERIC, never float: exact money
    currency     TEXT,
    value_date   DATE,
    counterparty TEXT,
    direction    TEXT,
    source       TEXT,                                -- internal | external
    status       TEXT                                 -- MATCHED | MATCHED_TOL | BREAK
);

-- 3. breaks — only the broken rows, enriched by the classifier.
CREATE TABLE breaks (
    id            BIGSERIAL     PRIMARY KEY,
    run_id        BIGINT        NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
    txn_id        TEXT          NOT NULL,
    break_type    TEXT,                                -- settlement_lag | fx_rounding | ...
    cash_or_stock TEXT,                                -- CASH | STOCK
    amount_diff   NUMERIC(18,2),
    days_diff     INTEGER,
    severity      TEXT,                                -- LOW | MEDIUM | HIGH
    status        TEXT          NOT NULL DEFAULT 'OPEN',
    created_at    TIMESTAMP     NOT NULL DEFAULT now()
);

-- 4. alerts — only breaks worth a human's attention right now.
CREATE TABLE alerts (
    id          BIGSERIAL       PRIMARY KEY,
    run_id      BIGINT          NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
    txn_id      TEXT            NOT NULL,
    rule        TEXT,                                -- structuring | velocity | round_amount
    severity    TEXT,
    message     TEXT,
    created_at  TIMESTAMP       NOT NULL DEFAULT now()
);

-- Indexes: every table is filtered by run_id constantly; breaks + alerts also by triage fields.
CREATE INDEX idx_transactions_run  ON transactions (run_id);
CREATE INDEX idx_breaks_run        ON breaks (run_id);
CREATE INDEX idx_breaks_severity   ON breaks (severity);
CREATE INDEX idx_breaks_status     ON breaks (status);
CREATE INDEX idx_alerts_run        ON alerts (run_id);
CREATE INDEX idx_alerts_rule       ON alerts (rule);