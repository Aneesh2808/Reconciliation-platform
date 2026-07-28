-- views.sql — dashboard-ready views over the LATEST run. Power BI imports these
-- directly (Get Data -> PostgreSQL -> pick the v_* views), so the report needs
-- almost no DAX. Re-run this file once after schema.sql; the views always follow
-- the newest run_id, so a fresh `make run` + Power BI "Refresh" shows new data.

-- 1. KPI cards (one row). match_rate is a FRACTION (0-1) so Power BI's Percentage
--    format renders it as 91.98% with no extra maths.
CREATE OR REPLACE VIEW v_kpis AS
WITH r AS (SELECT max(run_id) AS run_id FROM runs)
SELECT
    (SELECT n_transactions FROM runs JOIN r USING (run_id))                          AS total_transactions,
    (SELECT count(DISTINCT txn_id) FILTER (WHERE status IN ('MATCHED','MATCHED_TOL'))::numeric
          / NULLIF(count(DISTINCT txn_id), 0)
       FROM transactions t JOIN r USING (run_id))                                    AS match_rate,
    (SELECT count(*) FROM breaks b JOIN r USING (run_id) WHERE status = 'OPEN')      AS open_breaks,
    (SELECT COALESCE(sum(amount_diff), 0) FROM breaks b JOIN r USING (run_id))       AS outstanding_break_value,
    (SELECT count(*) FROM alerts a JOIN r USING (run_id))                            AS alerts_raised;

-- 2. Breaks by type (bar)
CREATE OR REPLACE VIEW v_breaks_by_type AS
SELECT break_type, count(*) AS n
FROM breaks
WHERE run_id = (SELECT max(run_id) FROM runs)
GROUP BY break_type
ORDER BY n DESC;

-- 3. Break ageing buckets (column). bucket_order drives axis sorting in Power BI
--    (set the bucket column's "Sort by column" to bucket_order).
CREATE OR REPLACE VIEW v_break_ageing AS
SELECT bucket, bucket_order, count(*) AS n
FROM (
    SELECT CASE
             WHEN days_diff IS NULL          THEN 'n/a'
             WHEN days_diff BETWEEN 0 AND 2  THEN '0-2d'
             WHEN days_diff BETWEEN 3 AND 5  THEN '3-5d'
             WHEN days_diff BETWEEN 6 AND 10 THEN '6-10d'
             ELSE '10d+'
           END AS bucket,
           CASE
             WHEN days_diff IS NULL          THEN 5
             WHEN days_diff BETWEEN 0 AND 2  THEN 1
             WHEN days_diff BETWEEN 3 AND 5  THEN 2
             WHEN days_diff BETWEEN 6 AND 10 THEN 3
             ELSE 4
           END AS bucket_order
    FROM breaks
    WHERE run_id = (SELECT max(run_id) FROM runs)
) s
GROUP BY bucket, bucket_order
ORDER BY bucket_order;

-- 4. Top counterparties by break count (bar). Break -> its transaction for the name.
CREATE OR REPLACE VIEW v_top_counterparties AS
SELECT t.counterparty, count(*) AS breaks
FROM breaks b
JOIN transactions t ON t.txn_id = b.txn_id AND t.run_id = b.run_id AND t.source = 'internal'
WHERE b.run_id = (SELECT max(run_id) FROM runs)
GROUP BY t.counterparty
ORDER BY breaks DESC;

-- 5. Break value trend over time (line)
CREATE OR REPLACE VIEW v_break_value_trend AS
SELECT t.value_date, COALESCE(sum(b.amount_diff), 0) AS break_value
FROM breaks b
JOIN transactions t ON t.txn_id = b.txn_id AND t.run_id = b.run_id AND t.source = 'internal'
WHERE b.run_id = (SELECT max(run_id) FROM runs)
GROUP BY t.value_date
ORDER BY t.value_date;

-- 6. Alerts by rule / severity (stacked bar)
CREATE OR REPLACE VIEW v_alerts_by_rule AS
SELECT rule, severity, count(*) AS n
FROM alerts
WHERE run_id = (SELECT max(run_id) FROM runs)
GROUP BY rule, severity
ORDER BY n DESC;