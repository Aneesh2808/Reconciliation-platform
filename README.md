# Reconciliation Platform

A transaction reconciliation and basic AML platform. It ingests an internal ledger and an external bank statement, matches them, classifies the mismatches ("breaks"), screens the ledger for a few transparent AML patterns, stores everything in SQL, grades itself against a labelled answer key, and reports through a dashboard.

Everything is config-driven and reproducible: `make run` executes the whole pipeline end-to-end and writes `reports/metrics.md`.

## What it does

```
internal.csv ─┐
              ├─ csv_adapter ─┐
external.csv ─┘               ├─ cleaning ─┬─ matching ─ results ─┬─ classifier ─ breaks
statement.sta ─ mt940_adapter ┘  (exact/  │  (exact/tol/fuzzy)   ├─ scoring ─ precision/recall/F1
                                  Decimal) │                      └─ risk_rules ─ alerts
                                           │                                │
                                           └────────────── db.load_run (idempotent by run_key) ──┐
                                                                                                  ▼
                                              PostgreSQL: runs · transactions · breaks · alerts
                                                                                                  │
                                              evaluate ─ reports/metrics.md ─ dashboard (Power BI / Streamlit)
```

- **Matching** is three-stage: exact, then within tolerance (amount band + settlement-day band), then fuzzy counterparty name (`rapidfuzz` `token_sort_ratio`). Anything else is a break whose reason names every dimension that failed.
- **Classification** turns technical break reasons into fund-accounting vocabulary (`amount_mismatch`, `settlement_lag`, `fx_rounding`, `missing_*`, …), tags each break cash-vs-stock, and assigns severity by materiality (relative **and** absolute) and ageing.
- **AML rules** are transparent and rule-based — `structuring` (a cluster of payments kept just under the reporting threshold), `velocity` (a burst of activity), `round_amount` — each writing an alert with a rule name, severity, and reason.
- **Evaluation** grades break detection with precision/recall/F1 against the generator's ground truth, and reports a false-positive rate per AML rule.

## Quickstart

```bash
make install          # install dependencies
make db-up            # start PostgreSQL (docker-compose; schema.sql auto-loads on first boot)
make run              # full pipeline -> populates the DB, writes reports/metrics.md
make test             # run the test suite (SQLite)
```

Open `reports/metrics.md` for the scorecard. `sql/queries.sql` holds the analytical queries behind the dashboard.

### Running without `make` (e.g. Windows PowerShell)

Each target is a one-liner; run the command directly:

```powershell
pip install -r requirements.txt                 # install
docker compose up -d                            # db-up
python -m src.recon.evaluate                    # run
python -m pytest tests/ -q                       # test
```

To run the test suite against real Postgres, use a **dedicated** database (the fixture drops and recreates every table):

```powershell
docker exec recon-db psql -U recon -d recon -c "CREATE DATABASE recon_test OWNER recon;"
$env:RECON_TEST_DB_URL="postgresql+psycopg2://recon:recon@localhost:5432/recon_test"
python -m pytest tests/test_db.py tests/test_risk_rules.py -q
Remove-Item Env:\RECON_TEST_DB_URL
```

## Data model

Four tables, narrowing from the whole run down to what needs a human:

| table | grain | holds |
| --- | --- | --- |
| `runs` | one per pipeline execution | `run_key` fingerprint, row counts — the audit anchor |
| `transactions` | every processed row (both feeds) | amount, currency, dates, and the match verdict per row |
| `breaks` | only the mismatches | break type, cash/stock, diffs, severity, status |
| `alerts` | only what's worth reviewing | AML rule, severity, message |

`schema.sql` is the canonical PostgreSQL DDL (and the docker-compose init script); `db.py` mirrors it in SQLAlchemy Core so the same shape works on the SQLite dev fallback and the Postgres target.

## Metrics

On the synthetic feed (labelled ground truth), current headline numbers:

- Break detection: **precision 1.00 · recall 1.00 · F1 1.00** across all six break classes.
- Match rate **91.98%**, 810 open breaks, 491 AML alerts.
- Every AML alert is a false positive by construction — the generator injects reconciliation breaks but **no laundering**, so the FP rate is the noise floor each rule produces at its threshold. See `reports/metrics.md`.

## Dashboard

A Power BI dashboard reads directly from PostgreSQL and shows the five KPI cards and five charts on one page. The `v_*` views in `sql/views.sql` pre-shape each visual (already filtered to the latest run), so the report needs almost no DAX. Full click-by-click build steps are in [`dashboard/POWERBI_GUIDE.md`](dashboard/POWERBI_GUIDE.md).

<!-- After building, capture the page and drop it here: -->
![Dashboard](reports\dashboard.png)

## Testing

45 tests across matching, classification, risk rules, and persistence, covering the decision boundaries and the branches real data never exercises (tie amounts, empty inputs, currency mismatch, immaterial-but-large diffs, stale lags, idempotent reload). The DB and risk suites run on **both** SQLite and Postgres from one environment variable.

## Design decisions

- **Exact money, never float.** Amounts are `Decimal` end-to-end and `NUMERIC(18,2)` in Postgres. SQLite has no numeric type, so a small `TypeDecorator` stores decimals as text there — cents never drift through floating point.
- **Idempotent by content.** Each run is fingerprinted by its inputs plus the config that drove them. Re-running the same reconciliation replaces that run's rows (counts stay flat); a genuinely new run gets a fresh `run_id`, so the audit trail still accumulates. Every load is one transaction.
- **Nothing hard-coded.** Tolerances, thresholds, and paths live in `config.yaml` — and are treated as materiality controls, not magic numbers. Changing a threshold is a config change and, by design, a new run.
- **Source-blind pipeline.** Adapters (CSV, MT940) each emit one common schema; cleaning, matching, and classification never know which source a row came from. A new feed format is a new adapter, nothing else.
- **The scorer choice matters more than the threshold.** Fuzzy names use `token_sort_ratio`, which scores the `"… CHASE"` breaks below the match threshold; `partial_ratio` would score them 100 and swallow every one.
- **Transparent AML.** Rule-based, not a black box — an alert must be explainable to a compliance officer and a regulator. The false-positive rate is measured so the precision/recall trade-off can be reasoned about.
- **Portable storage.** SQLAlchemy Core means one line in `config.yaml` switches between the SQLite dev fallback and the Postgres target; the two schemas can't drift because `db.py` is the single runtime definition.
- **Honest about the data.** `corporate_action` classification, currency-aware matching, and intraday velocity are defined or noted but not faked into results the Phase-1 generator can't support.

## Known limitations / production would add

- **Currency-aware matching** — matching currently compares amount, date, and name but not currency (all synthetic data is EUR). A currency guard is the next matcher rule.
- **Sanctions / PEP screening** (OFAC and equivalents), not just behavioural pattern rules.
- **Statistical / ML anomaly detection** alongside the transparent rules, with the rules as the explainable baseline.
- **Intraday velocity** (per-hour) once feeds carry timestamps; today the window is per-day because the statement is date-only.
- **Incremental / streaming loads** instead of a full reload per run, and **orchestration** (Airflow/Dagster) with scheduling, retries, and alerting.
- **Warehouse hardening** — roles and row-level security, and secrets management so credentials aren't in plaintext config.
- **A threshold-tuning loop** driven by analyst dispositions, turning false-positive feedback into calibrated precision/recall.

## Role-specific talking points

- **Data Engineer** — config-driven storage; the identical pipeline runs on SQLite in dev and Postgres in prod via one URL change, verified by running the same test suite against both. Idempotent, content-fingerprinted loads.
- **Risk Analyst** — structuring and velocity rules, transparent and threshold-driven; the false-positive rate is measured and the precision/recall trade-off is explicit — production tunes thresholds against analyst feedback.
- **Accounting / Fund Accounting** — tolerances as a materiality control, cash-vs-stock tagging, and a full audit trail of every reconciliation run keyed by `run_id`.
- **Fintech Engineer** — end-to-end system plus the banking domain: MT940 statements, reconciliation breaks, and basic AML controls.

## Narrative
- The AI summary is deterministic-by-construction: the model sees only pre-computed figures, a numeric guard discards any output containing a number not in the data, and a template fallback means the feature needs no API key and never breaks the build. Python owns the facts; the LLM only phrases them.