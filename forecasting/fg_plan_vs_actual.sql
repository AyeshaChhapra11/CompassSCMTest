-- FG plan-vs-actual backtest base table
-- Grain: target_month x lag x plan_version x node_code x model_code
--
-- Plan source : View_asterisk_plan_history (Domestic FG only -- the codes that
--               resolve to a real material in ZAPO_MATCATEGORY)
-- Actual      : sym_mseg BWART 131 (production GR) = scoring target
--               sym_mseg BWART 601 (sales issue)   = secondary, for demand-side scoring
--
-- Notes
--  * plan_history has ~0.8% duplicate (run,version,node,model,month) keys -> always SUM.
--  * node_code maps 1:1 onto mseg WERKS (A002/A003/A005/A010/CK01...).
--  * FULL OUTER JOIN so over-plan (plan, no actual) and miss (actual, no plan)
--    both survive into the metrics.
--  * lag = months between run_month and target month; 0 = current-month plan.

WITH plan AS (
  SELECT
    PARSE_DATE('%B-%Y', run_month)               AS run_dt,
    PARSE_DATE('%B-%Y', month)                   AS target_dt,
    DATE_DIFF(PARSE_DATE('%B-%Y', month),
              PARSE_DATE('%B-%Y', run_month), MONTH) AS lag,
    plan_version,
    node_code,
    model_code,
    SUM(plan_qty) AS plan_qty
  FROM `scm-supplychain-dev-274990.mm_auth_view.View_asterisk_plan_history`
  WHERE type_of_fg = 'Domestic'
    AND model_code IN (
      SELECT DISTINCT MATNR
      FROM `scm-supplychain-dev-274990.mm_auth_view.view_s4hana_ZAPO_MATCATEGORY`
    )
  GROUP BY 1,2,3,4,5,6
),

actual AS (
  SELECT
    MATNR AS model_code,
    WERKS AS node_code,
    DATE_TRUNC(BUDAT_MKPF, MONTH) AS target_dt,
    SUM(CASE WHEN BWART = '131'
             THEN (CASE WHEN SHKZG = 'S' THEN MENGE ELSE -MENGE END) END) AS actual_produced,
    SUM(CASE WHEN BWART = '601'
             THEN (CASE WHEN SHKZG = 'H' THEN MENGE ELSE -MENGE END) END) AS actual_dispatched
  FROM `scm-supplychain-dev-274990.mm_auth_view.view_s4hana_sym_mseg`
  WHERE BWART IN ('131','601')
    AND BUDAT_MKPF >= '2025-05-01'
    AND MATNR IN (
      SELECT DISTINCT MATNR
      FROM `scm-supplychain-dev-274990.mm_auth_view.view_s4hana_ZAPO_MATCATEGORY`
    )
  GROUP BY 1,2,3
),

-- one row per (version, lag) cell so an actual with no plan still lands somewhere
grid AS (
  SELECT DISTINCT plan_version, lag FROM plan
),

actual_grid AS (
  SELECT a.*, g.plan_version, g.lag
  FROM actual a CROSS JOIN grid g
)

SELECT
  COALESCE(p.target_dt,   a.target_dt)   AS target_month,
  COALESCE(p.lag,         a.lag)         AS lag,
  COALESCE(p.plan_version, a.plan_version) AS plan_version,
  COALESCE(p.node_code,   a.node_code)   AS node_code,
  COALESCE(p.model_code,  a.model_code)  AS model_code,
  DATE_SUB(COALESCE(p.target_dt, a.target_dt),
           INTERVAL COALESCE(p.lag, a.lag) MONTH) AS run_month,
  IFNULL(p.plan_qty, 0)                  AS plan_qty,
  IFNULL(a.actual_produced, 0)           AS actual_produced,
  IFNULL(a.actual_dispatched, 0)         AS actual_dispatched,
  CASE WHEN p.model_code IS NULL THEN 'unplanned'
       WHEN a.model_code IS NULL THEN 'no_actual'
       ELSE 'matched' END                AS coverage
FROM plan p
FULL OUTER JOIN actual_grid a
  ON  p.model_code   = a.model_code
  AND p.node_code    = a.node_code
  AND p.target_dt    = a.target_dt
  AND p.plan_version = a.plan_version
  AND p.lag          = a.lag
-- backtest window: first target month with all 6 lags available, through the
-- last month with complete actuals (Aug-2026 is partial as of 2026-08-11)
WHERE COALESCE(p.target_dt, a.target_dt) BETWEEN '2025-10-01' AND '2026-07-01'
