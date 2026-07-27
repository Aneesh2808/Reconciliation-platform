"""evaluate.py — the end-to-end run and the scorecard. `make run` is this file.

It executes the whole pipeline once (load -> clean -> match -> classify -> risk
-> persist), then grades it against the Phase-1 answer key and writes
reports/metrics.md — the artifact a recruiter actually reads.

Two graders, both reused rather than reinvented:
  break detection  precision / recall / F1 via scoring.py (vs ground_truth)
  AML rules        false-positive rate via risk_rules.py

Recall on the missing_* classes is the number that matters most: an unmatched
payment is unexplained cash. F1 is the single headline when you must pick one.

Persistence is best-effort: if the database is down the metrics still get
written (so `make run` works from a clean checkout without a server), and a
warning is logged. With Postgres up, the same run also lands in the tables the
dashboard reads.
"""
from __future__ import annotations
import logging
import os
import datetime as dt

import pandas as pd
from sqlalchemy.exc import OperationalError

from src.parsers.csv_adapter import load_csv
from src.parsers.cleaning import clean
from src.matching.matching import match, load_config, MATCHED, MATCHED_TOL
from src.recon.classifier import classify, load_classification_config
from src.recon.risk_rules import run_rules, false_positive_rates, load_risk_config
from src.recon.scoring import score, confusion, load_paths
from src.recon.db import get_engine, init_db, load_run, table_counts

log = logging.getLogger("recon")


def setup_logging(level: int = logging.INFO) -> None:
    logging.basicConfig(level=level, datefmt="%H:%M:%S",
                        format="%(asctime)s  %(levelname)-7s  %(message)s")


# --- run the pipeline -----------------------------------------------------
def build(paths: dict, cfg: dict, ccfg: dict, rcfg: dict):
    data = paths["data_dir"]
    log.info("loading feeds")
    internal = clean(load_csv(f"{data}/internal.csv", "internal"))
    external = clean(load_csv(f"{data}/external.csv", "external"))
    log.info("  internal=%d  external=%d", len(internal), len(external))

    log.info("matching")
    results = match(internal, external, **cfg)
    log.info("  %s", results["status"].value_counts().to_dict())

    log.info("classifying breaks")
    breaks = classify(results, internal, external, **ccfg)
    log.info("  breaks=%d", len(breaks))

    log.info("screening for AML patterns")
    alerts = run_rules(internal, **rcfg)                     # AML screens our own ledger
    log.info("  alerts=%d  %s", len(alerts),
             alerts["rule"].value_counts().to_dict() if not alerts.empty else {})

    truth = pd.read_csv(f"{data}/ground_truth.csv")
    return internal, external, results, breaks, alerts, truth


# --- headline KPIs (the dashboard cards) ----------------------------------
def kpis(internal, external, results, breaks, alerts) -> dict:
    paired_ok = results["status"].isin([MATCHED, MATCHED_TOL]).sum()
    diffs = breaks["amount_diff"].dropna()
    outstanding = sum(diffs) if len(diffs) else 0
    return {
        "total_transactions": len(internal) + len(external),
        "match_rate_pct": round(100 * paired_ok / len(results), 2) if len(results) else 0.0,
        "open_breaks": len(breaks),
        "outstanding_break_value_eur": float(outstanding),
        "alerts_raised": len(alerts),
    }


# --- render reports/metrics.md --------------------------------------------
def _md_table(df: pd.DataFrame) -> str:
    cols = list(df.columns)
    head = "| " + " | ".join(map(str, cols)) + " |"
    sep = "| " + " | ".join("---" for _ in cols) + " |"
    body = ["| " + " | ".join(str(v) for v in row) + " |"
            for row in df.itertuples(index=False)]
    return "\n".join([head, sep, *body])


def metrics_md(overall, per_class, conf, fp, kpi, run_id, counts) -> str:
    conf_reset = conf.reset_index().rename(columns={"index": "truth"})
    persisted = (f"run_id `{run_id}` — {counts}" if run_id is not None
                 else "not persisted (database unavailable at run time)")
    return f"""# Reconciliation metrics

_Generated {dt.datetime.now():%Y-%m-%d %H:%M} — reproducible from `make run`._

## Headline KPIs
| metric | value |
| --- | --- |
| Total transactions | {kpi['total_transactions']:,} |
| Match rate | {kpi['match_rate_pct']}% |
| Open breaks | {kpi['open_breaks']:,} |
| Outstanding break value | EUR {kpi['outstanding_break_value_eur']:,.2f} |
| Alerts raised | {kpi['alerts_raised']:,} |

## Break detection (all break types pooled, vs ground truth)
| metric | value |
| --- | --- |
| Precision | {overall['precision']} |
| Recall | {overall['recall']} |
| F1 | {overall['f1']} |
| Accuracy | {overall['accuracy']} |
| True breaks | {overall['true_breaks']:,} |
| Flagged | {overall['flagged']:,} |
| TP / FP / FN | {overall['tp']} / {overall['fp']} / {overall['fn']} |

Recall on the `missing_*` classes is the metric to watch: an unmatched payment is
unexplained cash.

### Per-class
{_md_table(per_class)}

### Confusion (truth x predicted)
{_md_table(conf_reset)}

## AML rules — false-positive rate
{_md_table(fp)}

The Phase-1 generator injects reconciliation breaks but **no laundering**, so by
construction there are zero true positives and every alert above is a false
positive. This is the noise floor each rule produces at its configured threshold:
tightening a threshold lowers it but also lowers recall on any real pattern —
production tunes this against analyst feedback.

## Persistence
{persisted}
"""


# --- persist (best effort) ------------------------------------------------
def persist(internal, external, breaks, results, alerts, run_cfg):
    try:
        engine = get_engine()
        init_db(engine)
        run_id = load_run(engine, internal, external, breaks,
                          results=results, alerts_df=alerts, config=run_cfg)
        counts = table_counts(engine)
        log.info("persisted run_id=%s  %s", run_id, counts)
        return run_id, counts
    except OperationalError as e:
        log.warning("database unavailable, skipping persist (%s)", e.__class__.__name__)
        return None, None


def main():
    setup_logging()
    paths = load_paths("config.yaml")
    cfg = load_config("config.yaml")
    ccfg = load_classification_config("config.yaml")
    rcfg = load_risk_config("config.yaml")

    internal, external, results, breaks, alerts, truth = build(paths, cfg, ccfg, rcfg)

    log.info("scoring against ground truth")
    per_class, overall = score(results, truth)
    conf = confusion(results, truth)
    fp = false_positive_rates(alerts, len(internal))
    kpi = kpis(internal, external, results, breaks, alerts)

    run_cfg = {"matching": cfg, "classification": ccfg, "risk": rcfg}
    run_id, counts = persist(internal, external, breaks, results, alerts, run_cfg)

    reports = paths["reports_dir"]
    os.makedirs(reports, exist_ok=True)
    per_class.to_csv(f"{reports}/scorecard.csv", index=False)
    with open(f"{reports}/metrics.md", "w") as fh:
        fh.write(metrics_md(overall, per_class, conf, fp, kpi, run_id, counts))
    log.info("wrote %s/metrics.md and %s/scorecard.csv", reports, reports)

    print("\n=== headline ===")
    print(f"  break F1        {overall['f1']}   (precision {overall['precision']}, recall {overall['recall']})")
    print(f"  match rate      {kpi['match_rate_pct']}%")
    print(f"  open breaks     {kpi['open_breaks']}")
    print(f"  alerts raised   {kpi['alerts_raised']}  (all false positives on clean synthetic data)")


if __name__ == "__main__":
    main()