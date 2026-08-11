-- =============================================================================
-- ops/08_cost_tags.sql
-- Purpose : Object tags for cost attribution. A COST_CENTER tag on every
--           billable compute container (warehouses, SPCS compute pools), the
--           observability tasks, and the event table, so metering can be sliced
--           by component.
-- Run as  : SYSADMIN (the tag, warehouses, pools, event table, grants), then
--           DLT_LOADER_ROLE (its own tasks).
-- Prereq  : prod/02_compute.sql, dev/02_compute.sql, ops/01 through ops/07.
--           Everything tagged below must already exist: ALTER ... SET TAG has no
--           IF EXISTS form, so a missing object fails the statement.
-- Apply   : make setup-ops CONFIRM=1
--
-- TWO TAGGING FEATURES SHARE A NAME AND THIS IS THE OBJECT-TAG HALF.
--   QUERY_TAG, the session parameter, answers "which job was this query". Object
--   tags answer "which component owns this warehouse hour" at the metering
--   level, where per-query attribution cannot reach: idle time and auto-suspend
--   tails belong to a warehouse, not to any query.
--
-- THE TAG DIMENSION IS THE COMPONENT, NOT THE DOMAIN.
--   ingestion / dev / ops. The tag follows the compute an object actually burns.
--   A task that is conceptually part of ingestion but runs on DLT_OPS_WH should
--   be tagged 'ops', because otherwise a task-level rollup disagrees with the
--   warehouse-level metering for the same credits.
--
-- DELIBERATELY NOT TAGGED
--   The ops views. CREATE OR REPLACE drops tags, so a view tag silently falls
--   off the next time ops/02, ops/03 or ops/04 is re-applied, and a stale tag
--   that still looks authoritative is worse than no tag.
--
--   The ops tables other than DLT_EVENTS. No metering join reaches a table, so a
--   tag there buys discoverability only, at the price of a permanent line in this
--   file for every future table. DLT_EVENTS is the exception: it is the largest
--   ops object by storage, its DDL is stable, and it anchors 'ops' for a future
--   TABLE_STORAGE_METRICS join.
--
-- KNOWN GAP: THE PER-PIPELINE TASKS ARE NOT TAGGED.
--   DLT_TASK_% tasks are generated from the registry by
--   deploy/tasks/generate_tasks.py, and this file cannot enumerate them because
--   the set is whatever the registry currently holds. Tagging them belongs in the
--   generator, so that a new pipeline's task is tagged from its first deploy, and
--   CREATE OR ALTER TASK preserves existing tags so it would survive re-applies.
--
--   This does NOT break cost attribution. SPCS credits are billed to the compute
--   pool and DLT_POOL is tagged 'ingestion' below, so the credits land in the
--   right bucket regardless. Only a task-level breakdown is missing.
--
-- THE COST JOIN, WHEN WANTED (ACCOUNT_USAGE, roughly 2h lag, 365d)
--   Warehouses join by id. The pool leg joins by NAME, because
--   SNOWPARK_CONTAINER_SERVICES_HISTORY carries only COMPUTE_POOL_NAME:
--
--     SELECT tr.TAG_VALUE, DATE_TRUNC('day', wm.START_TIME) AS DAY,
--            SUM(wm.CREDITS_USED) AS CREDITS
--     FROM SNOWFLAKE.ACCOUNT_USAGE.WAREHOUSE_METERING_HISTORY wm
--     JOIN SNOWFLAKE.ACCOUNT_USAGE.TAG_REFERENCES tr
--       ON tr.OBJECT_ID = wm.WAREHOUSE_ID AND tr.DOMAIN = 'WAREHOUSE'
--     WHERE tr.TAG_NAME = 'COST_CENTER'
--     GROUP BY 1, 2
--     UNION ALL
--     SELECT tr.TAG_VALUE, DATE_TRUNC('day', sh.START_TIME),
--            SUM(sh.CREDITS_USED)
--     FROM SNOWFLAKE.ACCOUNT_USAGE.SNOWPARK_CONTAINER_SERVICES_HISTORY sh
--     JOIN SNOWFLAKE.ACCOUNT_USAGE.TAG_REFERENCES tr
--       ON tr.OBJECT_NAME = sh.COMPUTE_POOL_NAME AND tr.DOMAIN = 'COMPUTE POOL'
--     WHERE tr.TAG_NAME = 'COST_CENTER'
--     GROUP BY 1, 2
--     ORDER BY 2, 1;
-- =============================================================================

-- ---------------------------------------------------------------------------
-- Section 1: the tag, the compute containers, the event table (SYSADMIN owns all
-- of them), and the APPLY grant section 2 depends on.
-- ---------------------------------------------------------------------------

USE ROLE SYSADMIN;

CREATE TAG IF NOT EXISTS DLT_DB.OPS.COST_CENTER
  ALLOWED_VALUES 'ingestion', 'dev', 'ops'
  COMMENT = 'Component-level cost attribution. Joined to WAREHOUSE_METERING_HISTORY and SNOWPARK_CONTAINER_SERVICES_HISTORY via TAG_REFERENCES.';

ALTER WAREHOUSE DLT_WH     SET TAG DLT_DB.OPS.COST_CENTER = 'ingestion';
ALTER WAREHOUSE DLT_OPS_WH SET TAG DLT_DB.OPS.COST_CENTER = 'ops';
ALTER WAREHOUSE DLT_DEV_WH SET TAG DLT_DB.OPS.COST_CENTER = 'dev';

-- The pools are where ingestion cost actually lives. DLT_WH only carries the
-- tasks' own MERGE queries, which are cheap next to the container time.
ALTER COMPUTE POOL DLT_POOL     SET TAG DLT_DB.OPS.COST_CENTER = 'ingestion';
ALTER COMPUTE POOL DLT_DEV_POOL SET TAG DLT_DB.OPS.COST_CENTER = 'dev';

ALTER TABLE DLT_DB.OPS.DLT_EVENTS SET TAG DLT_DB.OPS.COST_CENTER = 'ops';

-- Section 2 runs as the tasks' owner, which needs APPLY on the tag itself.
GRANT APPLY ON TAG DLT_DB.OPS.COST_CENTER TO ROLE DLT_LOADER_ROLE;

-- ---------------------------------------------------------------------------
-- Section 2: the observability tasks, owned by DLT_LOADER_ROLE (ops/06, ops/07)
-- ---------------------------------------------------------------------------

USE ROLE DLT_LOADER_ROLE;

ALTER TASK DLT_DB.OPS.OBS_REFRESH          SET TAG DLT_DB.OPS.COST_CENTER = 'ops';
ALTER TASK DLT_DB.OPS.OBS_REFRESH_SWEEP    SET TAG DLT_DB.OPS.COST_CENTER = 'ops';
ALTER TASK DLT_DB.OPS.DLT_EVENTS_RETENTION SET TAG DLT_DB.OPS.COST_CENTER = 'ops';
ALTER TASK DLT_DB.OPS.OBS_RETENTION        SET TAG DLT_DB.OPS.COST_CENTER = 'ops';

USE ROLE SYSADMIN;

-- ---------------------------------------------------------------------------
-- Verify:
--
--   SELECT OBJECT_NAME, DOMAIN, TAG_VALUE
--     FROM SNOWFLAKE.ACCOUNT_USAGE.TAG_REFERENCES
--    WHERE TAG_NAME = 'COST_CENTER'
--    ORDER BY DOMAIN, OBJECT_NAME;
--
-- ACCOUNT_USAGE lags, so for an immediate check use the local function instead:
--
--   SELECT SYSTEM$GET_TAG('DLT_DB.OPS.COST_CENTER', 'DLT_WH', 'WAREHOUSE');
-- ---------------------------------------------------------------------------
