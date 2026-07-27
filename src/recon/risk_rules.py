"""Risk / AML rules — transparent, defensible pattern detection over the ledger.

The matcher and classifier answer "do the books agree?". These rules answer a
different question — "does any of this activity look like financial crime?" — and
they screen the internal ledger (our own customers' transactions), not the pair.

Three rules, all rule-based on purpose. An AML alert has to be explainable to a
compliance officer and a regulator; a black-box score is not defensible in a SAR.
So each rule is a plain, auditable predicate with its threshold in config.yaml:

  structuring   many payments to one counterparty on one day kept JUST under the
                reporting threshold. NOT the naive `amount == 9999`: real
                structuring is a *cluster* below the line, so we look for >= k
                txns in [band*threshold, threshold) to the same counterparty/day.

  velocity      an unusual burst of activity from one counterparty. Classic
                velocity is per-hour, but the Phase-1 feed carries a value_date
                with no time-of-day, so this fires per-DAY instead — honest about
                the data it has, like the classifier's corporate_action. A feed
                with intraday timestamps would switch the window to hours with no
                logic change.

  round_amount  suspiciously round large figures (exact multiples of N above a
                size). On the current continuous-amount generator this fires
                almost never — kept for the typology and proven in tests rather
                than faked into the data.

False-positive rate: the Phase-1 generator injects reconciliation breaks but no
laundering typologies, so by construction there are zero true positives — every
alert here is a false positive. That is not a bug, it is the measurement the
guide asks for: the NOISE FLOOR each rule produces at a given threshold. It is
the number that motivates the whole precision/recall trade-off — tighten a
threshold and this falls, but so does recall on any real pattern. Production
tunes these against analyst feedback, not against a synthetic answer key.

Alerts are per-transaction (each flagged txn is a row) so counts, the "alerts
raised" KPI, and the false-positive rate are all exact; the message carries the
group context so an analyst sees why a single row was flagged.
"""
from __future__ import annotations
from decimal import Decimal
import pandas as pd
import yaml

# --- taxonomy -------------------------------------------------------------
STRUCTURING = "structuring"
VELOCITY = "velocity"
ROUND_AMOUNT = "round_amount"
RULES = [STRUCTURING, VELOCITY, ROUND_AMOUNT]

# structuring is deliberate threshold evasion (SAR-worthy); velocity is worth a
# look; a single round number is a weak signal on its own.
SEVERITY = {STRUCTURING: "HIGH", VELOCITY: "MEDIUM", ROUND_AMOUNT: "LOW"}

ALERT_COLS = ["txn_id", "rule", "severity", "message"]


def load_risk_config(path: str = "config.yaml") -> dict:
    with open(path) as fh:
        return yaml.safe_load(fh).get("risk", {})


def _empty() -> pd.DataFrame:
    return pd.DataFrame(columns=ALERT_COLS)


def _rows(fired: pd.DataFrame, rule: str, message: pd.Series) -> pd.DataFrame:
    """Assemble the common alert shape for a set of flagged rows."""
    if fired.empty:
        return _empty()
    return pd.DataFrame({"txn_id": fired["txn_id"].values,
                         "rule": rule,
                         "severity": SEVERITY[rule],
                         "message": message.values})[ALERT_COLS]


# --- the three rules ------------------------------------------------------
def structuring(df: pd.DataFrame, structuring_threshold: float = 10_000.0,
                structuring_band: float = 0.90, structuring_min_count: int = 3,
                **_) -> pd.DataFrame:
    """>= k near-threshold payments to one counterparty on one day."""
    thr = Decimal(str(structuring_threshold))
    lo = thr * Decimal(str(structuring_band))
    near = df[(df["amount"] >= lo) & (df["amount"] < thr)]
    if near.empty:
        return _empty()

    counts = near.groupby(["counterparty", "value_date"]).size().rename("_n")
    tagged = near.merge(counts, on=["counterparty", "value_date"])
    fired = tagged[tagged["_n"] >= int(structuring_min_count)]

    msg = fired.apply(
        lambda r: (f"sub-threshold clustering: one of {r['_n']} payments to "
                   f"{r['counterparty']} on {r['value_date']} in "
                   f"[EUR{lo:.0f}, EUR{thr:.0f})"), axis=1)
    return _rows(fired, STRUCTURING, msg)


def velocity(df: pd.DataFrame, velocity_max_per_day: int = 170, **_) -> pd.DataFrame:
    """More than N transactions from one counterparty on one day (date-only feed)."""
    counts = df.groupby(["counterparty", "value_date"]).size().rename("_n")
    tagged = df.merge(counts, on=["counterparty", "value_date"])
    fired = tagged[tagged["_n"] > int(velocity_max_per_day)]

    msg = fired.apply(
        lambda r: (f"high velocity: {r['_n']} transactions from {r['counterparty']} "
                   f"on {r['value_date']} (> {int(velocity_max_per_day)}/day)"), axis=1)
    return _rows(fired, VELOCITY, msg)


def round_amount(df: pd.DataFrame, round_multiple: float = 1_000.0,
                 round_min_amount: float = 10_000.0, **_) -> pd.DataFrame:
    """Exact multiples of `round_multiple` at or above `round_min_amount`."""
    mult = Decimal(str(round_multiple))
    floor = Decimal(str(round_min_amount))
    is_round = df["amount"].map(
        lambda a: a is not None and a >= floor and a % mult == 0)
    fired = df[is_round]

    msg = fired.apply(
        lambda r: (f"round amount EUR{r['amount']} "
                   f"(multiple of EUR{mult:.0f} >= EUR{floor:.0f})"), axis=1)
    return _rows(fired, ROUND_AMOUNT, msg)


# --- orchestration + scoring ---------------------------------------------
def run_rules(df: pd.DataFrame, **cfg) -> pd.DataFrame:
    """Run every rule over the ledger -> one alerts frame (source for the alerts table)."""
    parts = [structuring(df, **cfg), velocity(df, **cfg), round_amount(df, **cfg)]
    out = pd.concat(parts, ignore_index=True)
    return out if not out.empty else _empty()


def false_positive_rates(alerts: pd.DataFrame, n_transactions: int) -> pd.DataFrame:
    """Per-rule noise floor. TP=0 on the synthetic feed, so every alert is a FP;
    fp_rate = flagged / screened. On labelled production data this denominator
    would be the confirmed-clean set."""
    rows = []
    for rule in RULES:
        flagged = int((alerts["rule"] == rule).sum()) if not alerts.empty else 0
        rows.append(dict(rule=rule, severity=SEVERITY[rule], alerts=flagged,
                         fp_rate=round(flagged / n_transactions, 4) if n_transactions else 0.0))
    return pd.DataFrame(rows)


if __name__ == "__main__":
    from src.parsers.csv_adapter import load_csv
    from src.parsers.cleaning import clean
    from src.matching.matching import match, load_config
    from src.recon.classifier import classify, load_classification_config
    from src.recon.db import get_engine, init_db, load_run, table_counts, read_table, alerts as alerts_tbl

    cfg = load_config("config.yaml")
    ccfg = load_classification_config("config.yaml")
    rcfg = load_risk_config("config.yaml")

    internal = clean(load_csv("data/internal.csv", "internal"))
    external = clean(load_csv("data/external.csv", "external"))
    results = match(internal, external, **cfg)
    breaks_df = classify(results, internal, external, **ccfg)
    alerts_df = run_rules(internal, **rcfg)                # AML screens our own ledger

    print("risk config   :", rcfg)
    print("\nalerts raised :", len(alerts_df), "| distinct txns flagged:",
          alerts_df["txn_id"].nunique())
    print("\nby rule:")
    print(alerts_df["rule"].value_counts().to_string())
    print("\nfalse-positive rate per rule (every alert is a FP on clean synthetic data):")
    print(false_positive_rates(alerts_df, len(internal)).to_string(index=False))
    print("\nsample alerts:")
    print(alerts_df.head(5).to_string(index=False))

    # persist the full run — alerts finally land in the table they were built for
    engine = get_engine()
    init_db(engine)
    run_cfg = {"matching": cfg, "classification": ccfg, "risk": rcfg}
    run_id = load_run(engine, internal, external, breaks_df,
                      results=results, alerts_df=alerts_df, config=run_cfg)
    print("\nrun_id        :", run_id, "| row counts:", table_counts(engine))
    print("alerts by rule x severity in the DB:")
    got = read_table(engine, alerts_tbl, run_id)
    print(pd.crosstab(got["rule"], got["severity"]).to_string())