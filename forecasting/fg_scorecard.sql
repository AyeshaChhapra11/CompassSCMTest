-- Baseline accuracy of the EXISTING FG plan, by lag and plan version.
-- Self-contained: repeats the base CTEs from fg_plan_vs_actual.sql so it runs alone.
-- Scoring target = actual_produced (BWART 131). Swap to actual_dispatched for demand-side.

WITH plan AS (
  SELECT
    PARSE_DATE('%B-%Y', month) AS target_dt,
    DATE_DIFF(PARSE_DATE('%B-%Y', month),
              PARSE_DATE('%B-%Y', run_month), MONTH) AS lag,
    plan_version, node_code, model_code,
    SUM(plan_qty) AS plan_qty
  FROM `scm-supplychain-dev-274990.mm_auth_view.View_asterisk_plan_history`
  WHERE type_of_fg = 'Domestic'
    AND model_code IN (SELECT DISTINCT MATNR
                       FROM `scm-supplychain-dev-274990.mm_auth_view.view_s4hana_ZAPO_MATCATEGORY`)
  GROUP BY 1,2,3,4,5
),
actual AS (
  SELECT
    MATNR AS model_code, WERKS AS node_code,
    DATE_TRUNC(BUDAT_MKPF, MONTH) AS target_dt,
    SUM(CASE WHEN BWART = '131' THEN (CASE WHEN SHKZG='S' THEN MENGE ELSE -MENGE END) END) AS actual_produced,
    SUM(CASE WHEN BWART = '601' THEN (CASE WHEN SHKZG='H' THEN MENGE ELSE -MENGE END) END) AS actual_dispatched
  FROM `scm-supplychain-dev-274990.mm_auth_view.view_s4hana_sym_mseg`
  WHERE BWART IN ('131','601') AND BUDAT_MKPF >= '2025-05-01'
    AND MATNR IN (SELECT DISTINCT MATNR
                  FROM `scm-supplychain-dev-274990.mm_auth_view.view_s4hana_ZAPO_MATCATEGORY`)
  GROUP BY 1,2,3
),
grid AS (SELECT DISTINCT plan_version, lag FROM plan WHERE lag BETWEEN 0 AND 5),
actual_grid AS (SELECT a.*, g.plan_version, g.lag FROM actual a CROSS JOIN grid g),

joined AS (
  SELECT
    COALESCE(p.target_dt, a.target_dt)     AS target_month,
    COALESCE(p.lag, a.lag)                 AS lag,
    COALESCE(p.plan_version, a.plan_version) AS plan_version,
    COALESCE(p.node_code, a.node_code)     AS node_code,
    COALESCE(p.model_code, a.model_code)   AS model_code,
    IFNULL(p.plan_qty, 0)                  AS plan_qty,
    IFNULL(a.actual_produced, 0)           AS actual_produced,
    IFNULL(a.actual_dispatched, 0)         AS actual_dispatched
  FROM plan p
  FULL OUTER JOIN actual_grid a
    ON  p.model_code = a.model_code AND p.node_code = a.node_code
    AND p.target_dt  = a.target_dt  AND p.plan_version = a.plan_version
    AND p.lag        = a.lag
  WHERE COALESCE(p.target_dt, a.target_dt) BETWEEN '2025-10-01' AND '2026-07-01'
    AND COALESCE(p.lag, a.lag) BETWEEN 0 AND 5
)

SELECT
  plan_version,
  lag,
  COUNT(*)                                                         AS series_months,
  ROUND(SUM(plan_qty))                                             AS planned,
  ROUND(SUM(actual_produced))                                      AS actual,
  -- WMAPE: volume-weighted absolute error. The headline number.
  ROUND(SUM(ABS(plan_qty - actual_produced)) / NULLIF(SUM(actual_produced),0), 4) AS wmape,
  -- Bias: positive = systematic over-planning.
  ROUND(SUM(plan_qty - actual_produced)     / NULLIF(SUM(actual_produced),0), 4) AS bias,
  -- Share of model-months landing within +/-10% of actual.
  ROUND(COUNTIF(actual_produced > 0
                AND ABS(plan_qty - actual_produced) <= 0.10 * actual_produced)
        / NULLIF(COUNTIF(actual_produced > 0),0), 4)               AS hit_rate_10pct,
  COUNTIF(plan_qty > 0 AND actual_produced = 0)                    AS planned_never_built,
  COUNTIF(plan_qty = 0 AND actual_produced > 0)                    AS built_never_planned
FROM joined
GROUP BY 1,2
ORDER BY plan_version, lag
