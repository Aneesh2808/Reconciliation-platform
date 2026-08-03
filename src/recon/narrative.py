"""narrative.py — a one-paragraph, plain-English summary of the latest run.

Phase 8, the "AI narrative". The rule that makes this safe (and the only reason
it's worth putting on a CV): **Python owns every number, the model only phrases
them.** The model never sees the database, the pipeline, or a single raw row —
it sees a closed list of already-computed figures and is told to introduce no
others. Three things enforce that so a hallucinated number can't reach the file:

  1. the model is handed ONLY `_facts_block(summary)` — nothing else;
  2. `_verify_numbers` scans the reply and rejects any number not in the data;
  3. `template_narrative` is a deterministic f-string fallback that always
     produces a correct paragraph with no API key and no extra dependency.

So the LLM is a phrasing layer with a safety net, not a source of facts. With no
`anthropic` SDK / no `ANTHROPIC_API_KEY`, the template runs and the output is
identical every time — `make run`, CI, and offline all keep working.

It reads the SAME `v_*` views the Power BI dashboard reads (see sql/views.sql),
so the narrative and the dashboard are physically incapable of disagreeing.

Run:  python -m src.recon.narrative      # writes reports/narrative.md, prints it
"""
from __future__ import annotations
import logging
import os
import re
import datetime as dt

import pandas as pd
import yaml
from sqlalchemy import text
from sqlalchemy.exc import OperationalError, ProgrammingError

from src.recon.db import get_engine
from src.recon.scoring import load_paths

log = logging.getLogger("recon")

# Defaults so the file runs with an unchanged config.yaml (no `narrative:` block).
_DEFAULTS = {"enabled": True, "provider": "anthropic",
             "model": "claude-sonnet-4-6", "max_words": 70}


def load_narrative_config(path: str = "config.yaml") -> dict:
    """Optional `narrative:` block, merged over defaults. Mirrors the other loaders."""
    with open(path) as fh:
        section = (yaml.safe_load(fh) or {}).get("narrative") or {}
    return {**_DEFAULTS, **section}


# --- gather the facts (from the reporting views, latest run) ---------------
def summarize_run(engine, run_id: int | None = None) -> dict:
    """Pull the numbers the paragraph is allowed to mention. The v_* views already
    filter to max(run_id), so `run_id` is informational — we report which run it was."""
    def q(sql: str) -> pd.DataFrame:
        with engine.connect() as c:
            return pd.read_sql(text(sql), c)

    latest = int(q("SELECT max(run_id) AS r FROM runs")["r"].iloc[0])
    k = q("SELECT * FROM v_kpis").iloc[0]

    by_type = q("SELECT break_type, n FROM v_breaks_by_type ORDER BY n DESC")
    by_cp = q("SELECT counterparty, breaks FROM v_top_counterparties ORDER BY breaks DESC")
    # v_alerts_by_rule is per rule+severity; collapse to a per-rule total for "top rule".
    by_rule = (q("SELECT rule, n FROM v_alerts_by_rule")
               .groupby("rule", as_index=False)["n"].sum()
               .sort_values("n", ascending=False))

    def top(df: pd.DataFrame, label: str, count: str):
        return (None, 0) if df.empty else (df.iloc[0][label], int(df.iloc[0][count]))

    top_type, top_type_n = top(by_type, "break_type", "n")
    top_cp, top_cp_n = top(by_cp, "counterparty", "breaks")
    top_rule, top_rule_n = top(by_rule, "rule", "n")

    return {
        "run_id": latest,
        "total_transactions": int(k["total_transactions"]),
        # v_kpis stores match_rate as a fraction (0-1); the paragraph wants a percent.
        "match_rate_pct": round(float(k["match_rate"]) * 100, 2),
        "open_breaks": int(k["open_breaks"]),
        "outstanding_break_value_eur": round(float(k["outstanding_break_value"]), 2),
        "alerts_raised": int(k["alerts_raised"]),
        "top_break_type": top_type, "top_break_type_n": top_type_n,
        "top_counterparty": top_cp, "top_counterparty_n": top_cp_n,
        "top_alert_rule": top_rule, "top_alert_rule_n": top_rule_n,
    }


# --- deterministic paragraph (the guaranteed-safe output AND the fallback) --
def template_narrative(s: dict) -> str:
    """Every figure comes straight from `s`. No model, no network, fully reproducible."""
    parts = [
        f"Run {s['run_id']} reconciled {s['total_transactions']:,} transactions at a "
        f"{s['match_rate_pct']}% match rate, leaving {s['open_breaks']:,} open breaks "
        f"worth EUR {s['outstanding_break_value_eur']:,.0f}."
    ]
    if s["top_break_type"]:
        parts.append(
            f" The most common break type was {s['top_break_type']} "
            f"({s['top_break_type_n']:,}), and {s['top_counterparty']} had the most "
            f"breaks ({s['top_counterparty_n']:,})."
        )
    if s["alerts_raised"]:
        rule = f", most under the {s['top_alert_rule']} rule ({s['top_alert_rule_n']:,})" \
               if s["top_alert_rule"] else ""
        parts.append(f" AML screening raised {s['alerts_raised']:,} alerts{rule}.")
    return "".join(parts)


# --- numeric guard: no number in the prose may be absent from the data -----
def _allowed_numbers(s: dict) -> set[float]:
    vals = {float(v) for v in s.values() if isinstance(v, (int, float))}
    vals.add(float(dt.date.today().year))            # a year is a harmless mention
    return vals


_NUM = re.compile(r"[-+]?\d[\d,]*(?:\.\d+)?")


def _verify_numbers(text_out: str, allowed: set[float], money_tol: float = 1.0) -> bool:
    """True iff every numeric token in `text_out` matches a computed figure. One
    fabricated number and we discard the whole reply and use the template instead."""
    for tok in _NUM.findall(text_out):
        val = float(tok.replace(",", ""))
        if not any(abs(val - a) <= money_tol or val == a for a in allowed):
            log.warning("narrative: rejecting model output — unexplained number %s", tok)
            return False
    return True


# --- optional LLM phrasing layer (guarded; never a hard dependency) --------
def _facts_block(s: dict) -> str:
    lines = [
        f"run_id: {s['run_id']}",
        f"total_transactions: {s['total_transactions']}",
        f"match_rate_percent: {s['match_rate_pct']}",
        f"open_breaks: {s['open_breaks']}",
        f"outstanding_break_value_eur: {s['outstanding_break_value_eur']:.0f}",
        f"alerts_raised: {s['alerts_raised']}",
    ]
    if s["top_break_type"]:
        lines += [f"top_break_type: {s['top_break_type']} ({s['top_break_type_n']})",
                  f"top_counterparty: {s['top_counterparty']} ({s['top_counterparty_n']})"]
    if s["alerts_raised"] and s["top_alert_rule"]:
        lines.append(f"top_alert_rule: {s['top_alert_rule']} ({s['top_alert_rule_n']})")
    return "\n".join(lines)


_SYSTEM = (
    "You write ONE short, factual paragraph summarising a reconciliation run for a "
    "finance audience. Use ONLY the figures listed. Do NOT introduce any number, "
    "percentage, currency amount, date, or entity that is not in the list. No advice, "
    "no speculation, no adjectives about performance — plain past tense, {max_words} "
    "words maximum."
)


def _call_llm(summary: dict, cfg: dict) -> str | None:
    """Return model prose, or None on any problem (missing SDK/key/network/error).
    temperature=0 keeps it as reproducible as a model gets."""
    try:
        import anthropic                                   # optional — not in requirements
    except ImportError:
        log.info("narrative: anthropic SDK not installed, using deterministic template")
        return None
    if not os.getenv("ANTHROPIC_API_KEY"):
        log.info("narrative: ANTHROPIC_API_KEY unset, using deterministic template")
        return None
    try:
        client = anthropic.Anthropic()
        msg = client.messages.create(
            model=cfg["model"], max_tokens=300, temperature=0,
            system=_SYSTEM.format(max_words=cfg["max_words"]),
            messages=[{"role": "user", "content": _facts_block(summary)}],
        )
        return "".join(b.text for b in msg.content if getattr(b, "type", None) == "text").strip()
    except Exception as e:                                 # any API failure -> fall back
        log.warning("narrative: model call failed (%s), using template", e.__class__.__name__)
        return None


def narrate(summary: dict, cfg: dict) -> tuple[str, str]:
    """(paragraph, source). Prefers the model, but only if it passes the numeric
    guard; otherwise the deterministic template. Returns which was used."""
    if cfg.get("enabled", True):
        prose = _call_llm(summary, cfg)
        if prose and _verify_numbers(prose, _allowed_numbers(summary)):
            return prose, "llm"
    return template_narrative(summary), "template"


# --- entry point -----------------------------------------------------------
def main() -> None:
    logging.basicConfig(level=logging.INFO, datefmt="%H:%M:%S",
                        format="%(asctime)s  %(levelname)-7s  %(message)s")
    cfg = load_narrative_config("config.yaml")
    try:
        engine = get_engine()
        summary = summarize_run(engine)
    except OperationalError:
        log.error("database unavailable — start it (docker compose up -d) and run the "
                  "pipeline first (python -m src.recon.evaluate).")
        raise SystemExit(1)
    except ProgrammingError:
        log.error("reporting views missing — create them once: "
                  "psql ... -f sql/views.sql")
        raise SystemExit(1)

    paragraph, source = narrate(summary, cfg)

    reports = load_paths("config.yaml")["reports_dir"]
    os.makedirs(reports, exist_ok=True)
    out = f"{reports}/narrative.md"
    with open(out, "w") as fh:
        fh.write(f"# Run narrative\n\n"
                 f"_Generated {dt.datetime.now():%Y-%m-%d %H:%M} "
                 f"(source: {source}) — figures computed in Python, "
                 f"prose is descriptive only._\n\n{paragraph}\n")
    log.info("wrote %s (source: %s)", out, source)
    print("\n" + paragraph + "\n")


if __name__ == "__main__":
    main()