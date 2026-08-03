# Reconciliation platform — common tasks.
# On Windows without `make`, run the command under each target directly
# (see the README "Running without make" section).

PYTHON  ?= python
COMPOSE ?= docker compose
PG_TEST_URL = postgresql+psycopg2://recon:recon@localhost:5432/recon_test

.PHONY: help install db-up db-down data run test test-pg clean

help:
	@echo "make install   install Python dependencies"
	@echo "make db-up     start PostgreSQL via docker-compose"
	@echo "make db-down   stop PostgreSQL"
	@echo "make data      regenerate the synthetic feeds (seed-fixed -> identical every time)"
	@echo "make run       full pipeline + write reports/metrics.md"
	@echo "make test      run the test suite on SQLite"
	@echo "make test-pg   run the DB + risk tests against a throwaway Postgres db"
	@echo "make clean     remove caches and the local SQLite db"

install:
	$(PYTHON) -m pip install -r requirements.txt

db-up:
	$(COMPOSE) up -d

db-down:
	$(COMPOSE) down

data:                                   # adjust the module path if your generator lives elsewhere
	$(PYTHON) -m src.data_generator

run:                                    # the end-to-end entrypoint (evaluate.py)
	$(PYTHON) -m src.recon.evaluate

test:
	$(PYTHON) -m pytest tests/ -q

test-pg:                                # tests DROP tables -> always a dedicated test db, never prod
	$(COMPOSE) exec -T db psql -U recon -d recon -c "CREATE DATABASE recon_test OWNER recon;" || true
	RECON_TEST_DB_URL=$(PG_TEST_URL) $(PYTHON) -m pytest tests/test_db.py tests/test_risk_rules.py -q

clean:
	rm -rf .pytest_cache **/__pycache__ recon.db reports/scorecard.csv