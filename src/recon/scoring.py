"""Scoring — grade the matching engine against the Phase-1 answer key.

The crosstab was eyeballed; this makes the number reproducible. Metrics are
computed by hand rather than pulled from sklearn: one less dependency, and in
an interview you want to be able to derive precision and recall on a whiteboard.

    precision = TP / (TP + FP)   of the breaks we raised, how many were real?
                                 low precision -> analysts drown in false alarms
    recall    = TP / (TP + FN)   of the real breaks, how many did we catch?
                                 low recall -> real money problems go unnoticed
    f1        = harmonic mean    single number when you must pick one

In reconciliation, recall on missing_* is the metric that gets you fired if it
slips: an unmatched payment is unexplained cash.
"""
from __future__ import annotations
import os
import pandas as pd
import yaml

MATCH_LABEL = "match"


def load_paths(path: str = "config.yaml") -> dict:
    with open(path) as fh:
        return yaml.safe_load(fh)["paths"]


def to_predicted_label(results: pd.DataFrame) -> pd.Series:
    """Engine output -> the same vocabulary the answer key uses."""
    return results["reason"].where(results["status"] == "BREAK", MATCH_LABEL)


def score(results: pd.DataFrame, truth: pd.DataFrame) -> tuple[pd.DataFrame, dict]:
    df = results.assign(predicted=to_predicted_label(results)) \
                .merge(truth, on="txn_id", how="outer", indicator=True)

    # coverage check — scoring a partial join silently inflates every metric
    missing = df.loc[df["_merge"] != "both", "txn_id"].tolist()
    if missing:
        raise ValueError(f"results/truth do not cover the same txn_ids: {missing[:5]}")

    y_true, y_pred = df["expected_status"], df["predicted"]

    rows = []
    for label in sorted(set(y_true) | set(y_pred)):
        tp = int(((y_pred == label) & (y_true == label)).sum())
        fp = int(((y_pred == label) & (y_true != label)).sum())
        fn = int(((y_pred != label) & (y_true == label)).sum())
        precision = tp / (tp + fp) if tp + fp else 0.0
        recall = tp / (tp + fn) if tp + fn else 0.0
        f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
        rows.append(dict(label=label, support=int((y_true == label).sum()),
                         tp=tp, fp=fp, fn=fn,
                         precision=round(precision, 4),
                         recall=round(recall, 4), f1=round(f1, 4)))
    per_class = pd.DataFrame(rows)

    # headline: break vs not-a-break, ignoring which flavour of break
    t_break, p_break = y_true != MATCH_LABEL, y_pred != MATCH_LABEL
    tp = int((p_break & t_break).sum())
    fp = int((p_break & ~t_break).sum())
    fn = int((~p_break & t_break).sum())
    precision = tp / (tp + fp) if tp + fp else 0.0
    recall = tp / (tp + fn) if tp + fn else 0.0
    overall = dict(
        rows=len(df), true_breaks=int(t_break.sum()), flagged=int(p_break.sum()),
        tp=tp, fp=fp, fn=fn,
        precision=round(precision, 4), recall=round(recall, 4),
        f1=round(2 * precision * recall / (precision + recall), 4) if precision + recall else 0.0,
        accuracy=round(float((y_true == y_pred).mean()), 4),
    )
    return per_class, overall


def confusion(results: pd.DataFrame, truth: pd.DataFrame) -> pd.DataFrame:
    df = results.assign(predicted=to_predicted_label(results)).merge(truth, on="txn_id")
    return pd.crosstab(df["expected_status"], df["predicted"],
                       rownames=["truth"], colnames=["predicted"])


if __name__ == "__main__":
    from src.parsers.csv_adapter import load_csv
    from src.parsers.cleaning import clean
    from src.matching.matching import match, load_config

    paths, cfg = load_paths("config.yaml"), load_config("config.yaml")
    data_dir, reports_dir = paths["data_dir"], paths["reports_dir"]

    internal = clean(load_csv(f"{data_dir}/internal.csv", "internal"))
    external = clean(load_csv(f"{data_dir}/external.csv", "external"))
    truth = pd.read_csv(f"{data_dir}/ground_truth.csv")

    results = match(internal, external, **cfg)
    per_class, overall = score(results, truth)

    print("=== break detection (all break types pooled) ===")
    for k, v in overall.items():
        print(f"  {k:13} {v}")

    print("\n=== per class ===")
    print(per_class.to_string(index=False))

    print("\n=== confusion (truth x predicted) ===")
    print(confusion(results, truth).to_string())

    os.makedirs(reports_dir, exist_ok=True)
    per_class.to_csv(f"{reports_dir}/scorecard.csv", index=False)
    print(f"\nwrote {reports_dir}/scorecard.csv")