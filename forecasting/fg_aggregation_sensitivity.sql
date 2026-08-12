-- How much of the plan error is VOLUME error vs MIX error?
-- Same data, same lag, scored at three levels of aggregation. If WMAPE collapses
-- as you aggregate, the plan gets total volume roughly right and misses on
-- model/plant mix -- which is a different modelling problem than getting volume right.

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
  SELECT MATNR AS model_code, WERKS AS node_code,
         DATE_TRUNC(BUDAT_MKPF, MONTH) AS target_dt,
         SUM(CASE WHEN SHKZG='S' THEN MENGE ELSE -MENGE END) AS actual_produced
  FROM `scm-supplychain-dev-274990.mm_auth_view.view_s4hana_sym_mseg`
  WHERE BWART = '131' AND BUDAT_MKPF >= '2025-05-01'
    AND MATNR IN (SELECT DISTINCT MATNR
                  FROM `scm-supplychain-dev-274990.mm_auth_view.view_s4hana_ZAPO_MATCATEGORY`)
  GROUP BY 1,2,3
),
grid AS (SELECT DISTINCT plan_version, lag FROM plan WHERE lag BETWEEN 0 AND 5),
actual_grid AS (SELECT a.*, g.plan_version, g.lag FROM actual a CROSS JOIN grid g),
joined AS (
  SELECT
    COALESCE(p.target_dt, a.target_dt)       AS target_month,
    COALESCE(p.lag, a.lag)                   AS lag,
    COALESCE(p.plan_version, a.plan_version) AS plan_version,
    COALESCE(p.node_code, a.node_code)       AS node_code,
    COALESCE(p.model_code, a.model_code)     AS model_code,
    IFNULL(p.plan_qty, 0)                    AS plan_qty,
    IFNULL(a.actual_produced, 0)             AS actual_produced
  FROM plan p
  FULL OUTER JOIN actual_grid a
    ON  p.model_code = a.model_code AND p.node_code = a.node_code
    AND p.target_dt  = a.target_dt  AND p.plan_version = a.plan_version
    AND p.lag = a.lag
  WHERE COALESCE(p.target_dt, a.target_dt) BETWEEN '2025-10-01' AND '2026-07-01'
    AND COALESCE(p.lag, a.lag) BETWEEN 0 AND 5
),

lvl_model AS (  -- finest: model x plant x month  (what the scorecard uses)
  SELECT 'model_x_plant' AS level, plan_version, lag,
         SUM(ABS(plan_qty - actual_produced)) AS abs_err, SUM(actual_produced) AS act
  FROM joined GROUP BY 1,2,3
),
lvl_node AS (   -- plant total per month: mix across models cancels out
  SELECT 'plant_total' AS level, plan_version, lag,
         SUM(ABS(p - a)) AS abs_err, SUM(a) AS act
  FROM (SELECT plan_version, lag, node_code, target_month,
               SUM(plan_qty) p, SUM(actual_produced) a
        FROM joined GROUP BY 1,2,3,4)
  GROUP BY 1,2,3
),
lvl_total AS ( -- national total per month: only volume error remains
  SELECT 'national_total' AS level, plan_version, lag,
         SUM(ABS(p - a)) AS abs_err, SUM(a) AS act
  FROM (SELECT plan_version, lag, target_month,
               SUM(plan_qty) p, SUM(actual_produced) a
        FROM joined GROUP BY 1,2,3)
  GROUP BY 1,2,3
)

SELECT level, plan_version, lag, ROUND(abs_err/NULLIF(act,0), 4) AS wmape
FROM (SELECT * FROM lvl_model UNION ALL SELECT * FROM lvl_node UNION ALL SELECT * FROM lvl_total)
ORDER BY plan_version, lag,
         CASE level WHEN 'model_x_plant' THEN 1 WHEN 'plant_total' THEN 2 ELSE 3 END
