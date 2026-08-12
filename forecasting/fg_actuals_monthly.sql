-- Training data: monthly FG production actuals by model x plant.
-- May-2020 .. current. 6,358 model x plant series, ~80k units/month national.
-- Dense grid (zero-filled) so time-series models see the gaps as real zeros
-- rather than as missing periods -- FG variants churn in and out constantly.

WITH raw AS (
  SELECT
    MATNR AS model_code,
    WERKS AS node_code,
    DATE_TRUNC(BUDAT_MKPF, MONTH) AS target_month,
    SUM(CASE WHEN BWART='131' THEN (CASE WHEN SHKZG='S' THEN MENGE ELSE -MENGE END) END) AS produced,
    SUM(CASE WHEN BWART='601' THEN (CASE WHEN SHKZG='H' THEN MENGE ELSE -MENGE END) END) AS dispatched
  FROM `scm-supplychain-dev-274990.mm_auth_view.view_s4hana_sym_mseg`
  WHERE BWART IN ('131','601')
    AND MATNR IN (SELECT DISTINCT MATNR
                  FROM `scm-supplychain-dev-274990.mm_auth_view.view_s4hana_ZAPO_MATCATEGORY`)
  GROUP BY 1,2,3
),
-- life-span of each series, so we zero-fill only between first and last activity
span AS (
  SELECT model_code, node_code,
         MIN(target_month) AS first_m, MAX(target_month) AS last_m
  FROM raw WHERE produced > 0 GROUP BY 1,2
),
dense AS (
  SELECT s.model_code, s.node_code, m AS target_month
  FROM span s, UNNEST(GENERATE_DATE_ARRAY(s.first_m, s.last_m, INTERVAL 1 MONTH)) AS m
)

SELECT
  d.model_code,
  d.node_code,
  d.target_month,
  IFNULL(r.produced, 0)   AS produced,
  IFNULL(r.dispatched, 0) AS dispatched,
  -- attributes worth having as model features / grouping keys
  z.MODL_CD, z.CATEGORY, z.ZFUEL, z.TRANS, z.ZTRIM_LVL,
  z.PROD_SEG_CD, z.VEH_TYPE, z.MAKTX
FROM dense d
LEFT JOIN raw r
  ON d.model_code = r.model_code AND d.node_code = r.node_code
 AND d.target_month = r.target_month
LEFT JOIN (
  SELECT MATNR, ANY_VALUE(MODL_CD) MODL_CD, ANY_VALUE(CATEGORY) CATEGORY,
         ANY_VALUE(ZFUEL) ZFUEL, ANY_VALUE(TRANS) TRANS, ANY_VALUE(ZTRIM_LVL) ZTRIM_LVL,
         ANY_VALUE(PROD_SEG_CD) PROD_SEG_CD, ANY_VALUE(VEH_TYPE) VEH_TYPE, ANY_VALUE(MAKTX) MAKTX
  FROM `scm-supplychain-dev-274990.mm_auth_view.view_s4hana_ZAPO_MATCATEGORY`
  GROUP BY MATNR
) z ON d.model_code = z.MATNR
ORDER BY d.model_code, d.node_code, d.target_month
