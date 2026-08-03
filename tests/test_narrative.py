"""Tests for the Phase-8 narrative. These cover the safety contract only — the
deterministic template and the numeric guard — so they need no database and no
API key (the whole point is that path always works). `summarize_run` is thin SQL
over the same views the dashboard reads and is exercised by running the tool.
"""
from src.recon import narrative as N


def _summary(**over):
    s = {
        "run_id": 7, "total_transactions": 19944, "match_rate_pct": 91.98,
        "open_breaks": 810, "outstanding_break_value_eur": 5389.0, "alerts_raised": 491,
        "top_break_type": "settlement_lag", "top_break_type_n": 205,
        "top_counterparty": "BARCLAYS", "top_counterparty_n": 143,
        "top_alert_rule": "velocity", "top_alert_rule_n": 354,
    }
    s.update(over)
    return s


def test_template_uses_only_real_figures():
    s = _summary()
    para = N.template_narrative(s)
    # the guard passing on the template is the core invariant: Python-owned numbers only
    assert N._verify_numbers(para, N._allowed_numbers(s))
    assert "19,944" in para and "91.98%" in para and "491" in para


def test_guard_rejects_a_fabricated_number():
    s = _summary()
    bad = N.template_narrative(s) + " Exposure hit EUR 999999."
    assert not N._verify_numbers(bad, N._allowed_numbers(s))


def test_guard_allows_thousands_separator_variants():
    # model may drop or keep commas; 19944 and 19,944 are the same value
    s = _summary()
    assert N._verify_numbers("Processed 19944 rows and 19,944 again.", N._allowed_numbers(s))


def test_zero_alerts_omits_the_alert_clause():
    s = _summary(alerts_raised=0, top_alert_rule=None, top_alert_rule_n=0)
    para = N.template_narrative(s)
    assert "alert" not in para.lower()


def test_no_breaks_still_produces_a_sentence():
    s = _summary(open_breaks=0, top_break_type=None, top_break_type_n=0,
                 top_counterparty=None, top_counterparty_n=0)
    para = N.template_narrative(s)
    assert para.startswith("Run 7 reconciled") and "0 open breaks" in para


def test_narrate_falls_back_to_template_when_disabled():
    # enabled=False must skip the model entirely -> deterministic, offline-safe
    s = _summary()
    text_out, source = N.narrate(s, {"enabled": False})
    assert source == "template" and text_out == N.template_narrative(s)


def test_facts_block_is_the_closed_figure_set():
    fb = N._facts_block(_summary())
    for needle in ("run_id: 7", "match_rate_percent: 91.98",
                   "top_alert_rule: velocity (354)"):
        assert needle in fb