-- Current-state Dynamic Table: collapses the append-only change log to one row per key,
-- keeping the latest change (_cdc_seq DESC) and dropping deleted rows (_deleted=TRUE).
-- Replace {{pk}} with the primary key column(s); list business columns in the SELECT.
-- Lower target_lag if the merged table must be fresher than the landing table.

CREATE OR REPLACE DYNAMIC TABLE {{database}}.{{schema}}.{{current_table}}
  TARGET_LAG = '{{target_lag}}'
  WAREHOUSE = {{warehouse}}
AS
SELECT
    -- >>> business columns to expose (exclude the _cdc_* / _landed_at bookkeeping) <<<
    id
    -- , ... other columns ...
FROM (
    SELECT *,
           ROW_NUMBER() OVER (PARTITION BY {{pk}} ORDER BY _cdc_seq DESC) AS _rn
    FROM {{database}}.{{schema}}.{{landing_table}}
)
WHERE _rn = 1 AND _deleted = FALSE;
