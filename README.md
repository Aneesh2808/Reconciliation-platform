# Reconciliation Platform

Matches an internal ledger against an external bank statement, classifies the breaks, runs basic AML rules, stores results in SQL, and reports them.

## Architecture
_Diagram added at Phase 6._

## How to run
_Filled in as phases land._

## Design decisions
- SQLite for fast local dev, migrating to PostgreSQL once the schema stabilizes.
- Configuration (thresholds, paths) externalized to `config.yaml`.

## Production would add
- Real bank formats beyond MT940 (MT103, ISO 20022), sanctions/PEP screening, a warehouse + orchestration.