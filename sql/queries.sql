-- queries.sql — the analytical queries behind the dashboard (section 6 of the guide).
-- Every query targets the most recent run so the dashboard always shows the latest
-- reconciliation; swap `(SELECT max(run_id) FROM runs)` for a fixed id to inspect history.

-- ============================================================ KPI cards ===

-- Total transactions · match rate · open breaks · outstanding break value · alerts raised
WITH r AS (SELECT max(run_id) AS run_id FROM runs)
SELECT
    (SELECT n_transactions FROM runs, r WHERE runs.run_id = r.run_id)                       AS total_transactions,
    round(100.0 * (SELECT count(DISTINCT txn_id) FROM transactions t, r
                   WHERE t.run_id = r.run_id AND t.status IN ('MATCHED','MATCHED_TOL'))
                / NULLIF((SELECT count(DISTINCT txn_id) FROM transactions t, r WHERE t.run_id = r.run_id), 0), 2)
                                                                                            AS match_rate_pct,
    (SELECT count(*) FROM breaks b, r WHERE b.run_id = r.run_id AND b.status = 'OPEN')      AS open_breaks,
    (SELECT COALESCE(sum(amount_diff), 0) FROM breaks b, r WHERE b.run_id = r.run_id)       AS outstanding_break_value,
    (SELECT count(*) FROM alerts a, r WHERE a.run_id = r.run_id)                            AS alerts_raised;

-- ============================================================== charts ====

-- Breaks by type (bar)
SELECT break_type, count(*) AS n
FROM breaks
WHERE run_id = (SELECT max(run_id) FROM runs)
GROUP BY break_type
ORDER BY n DESC;

-- Break ageing buckets (column). Bucketed by settlement lag (days_diff); true
-- calendar ageing would use now() - created_at once runs accumulate over days.
SELECT CASE
         WHEN days_diff IS NULL      THEN 'n/a'
         WHEN days_diff BETWEEN 0 AND 2  THEN '0-2d'
         WHEN days_diff BETWEEN 3 AND 5  THEN '3-5d'
         WHEN days_diff BETWEEN 6 AND 10 THEN '6-10d'
         ELSE '10d+'
       END AS bucket,
       count(*) AS n
FROM breaks
WHERE run_id = (SELECT max(run_id) FROM runs)
GROUP BY bucket
ORDER BY min(days_diff) NULLS LAST;

-- Top counterparties by break count (bar). Break -> its transaction for the name.
SELECT t.counterparty, count(*) AS breaks
FROM breaks b
JOIN transactions t ON t.txn_id = b.txn_id AND t.run_id = b.run_id AND t.source = 'internal'
WHERE b.run_id = (SELECT max(run_id) FROM runs)
GROUP BY t.counterparty
ORDER BY breaks DESC;

-- Break value trend over time (line). Sum of amount differences by value date.
SELECT t.value_date, COALESCE(sum(b.amount_diff), 0) AS break_value
FROM breaks b
JOIN transactions t ON t.txn_id = b.txn_id AND t.run_id = b.run_id AND t.source = 'internal'
WHERE b.run_id = (SELECT max(run_id) FROM runs)
GROUP BY t.value_date
ORDER BY t.value_date;

-- Alerts by rule / severity (stacked bar)
SELECT rule, severity, count(*) AS n
FROM alerts
WHERE run_id = (SELECT max(run_id) FROM runs)
GROUP BY rule, severity
ORDER BY n DESC;