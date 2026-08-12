-- =============================================================================
-- ops/04_run_tables.sql
-- Purpose : The run-summary tables. TASK_RUNS (one row per scheduled Task run)
--           and PIPELINE_RUNS (one row per pipeline run, every target database),
--           plus the passthrough view and grants.
-- Run as  : DLT_LOADER_ROLE, which owns them.
-- Prereq  : ops/01 (grants), ops/02 and ops/03 (tables and streams).
-- Apply   : make setup-ops CONFIRM=1
--
-- This file owns the SHAPE of the run layer. The procedure that fills these
-- tables is ops/05, and the tasks that call it are ops/06. Splitting it that way
-- keeps the column definitions reviewable on their own: the procedure is long,
-- and a column rename should not require reading 600 lines of merge logic to
-- find.
--
-- WHY TABLES, AND WHAT THE REFRESH MODEL IS
--   A view stack over the raw telemetry costs 4.6 to 6.0 seconds per uncached
--   query, with compile time exceeding execution and the result cache
--   disqualified throughout. Here the parse and rollup run ONCE per data
--   arrival: SPCS flushes container events, the ops/02 and ops/03 streams have
--   data, OBS_REFRESH fires itself (minimum 60s between fires), SP_OBS_REFRESH
--   drains the streams and re-merges these tables. Reads are plain table scans.
--
--   The normal path is purely event-driven. No schedule keeps it fresh.
--
--   TWO SITUATIONS PRODUCE NO EVENT, so nothing triggers, and they are why
--   OBS_REFRESH_SWEEP exists on a 4-hour cron:
--
--     A container that dies before producing a single line. This is the failure
--     class most worth seeing, and it is precisely the one that cannot announce
--     itself.
--
--     A run whose final SUCCEEDED or FAILED verdict lands in task-history
--     metadata after its last event flush.
--
--   Both self-heal on the next fire from ANY run, so the sweep only bounds how
--   long that can take. The accepted trade is explicit: state is as-of the last
--   refresh, not as-of the query.
--
-- ONE PIPELINE_RUNS TABLE, NOT ONE VIEW PER TARGET DATABASE
--   ops/05 loops target databases read from DLT_DB.OPS.PIPELINE_REGISTRY at run
--   time and composes <TARGET_DATABASE>_PROD_DB.OPS._DLT_RUNS per iteration, so
--   adding a pipeline or a whole new target needs ZERO new observability
--   objects. Rows appear the moment its first pipeline completes.
-- =============================================================================

USE ROLE DLT_LOADER_ROLE;

-- ---------------------------------------------------------------------------
-- 1. TASK_RUNS: one row per scheduled Task run, rollups baked in.
--
-- QUERY_ID is the key. It is the only identifier that appears in both
-- TASK_HISTORY and the container telemetry, which is what lets the two be
-- joined at all.
--
-- Timestamps stay TIMESTAMP_LTZ exactly as TASK_HISTORY returns them. Any
-- consumer formatting them as UTC ISO strings depends on the type, so changing
-- it here changes output several layers away. The event table is NTZ-holding-UTC
-- instead, and ops/05 converts between them at the join rather than in storage.
--
-- IF NOT EXISTS, never OR REPLACE: this accumulates history beyond what
-- INFORMATION_SCHEMA.TASK_HISTORY retains.
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS DLT_DB.OPS.TASK_RUNS (
    PIPELINE                VARCHAR,
    TASK_NAME               VARCHAR,
    QUERY_ID                VARCHAR,        -- the key
    SERVICE_NAME            VARCHAR,
    COMPUTE_POOL            VARCHAR,
    NODE_INSTANCE_FAMILY    VARCHAR,
    HISTORY_SOURCE          VARCHAR,        -- 'live' or 'account_usage'
    STATE                   VARCHAR,
    TASK_ERROR_MESSAGE      VARCHAR,
    EXIT_STATUS             VARCHAR,
    SCHEDULED_TIME          TIMESTAMP_LTZ,
    RUN_STARTED_AT          TIMESTAMP_LTZ,
    RUN_ENDED_AT            TIMESTAMP_LTZ,
    DURATION_S              NUMBER,
    CONTAINER_SPAN_S        NUMBER,
    STARTUP_OVERHEAD_S      NUMBER,
    LOG_LINES               NUMBER,
    ERROR_LINES             NUMBER,
    WARNING_LINES           NUMBER,
    UNPARSED_LINES          NUMBER,
    PIPELINE_FROM_LOG       VARCHAR,
    METRIC_SAMPLES          NUMBER,
    CPU_CORES_MAX           FLOAT,
    CPU_SAMPLES             NUMBER,
    CPU_CORES_LIMIT         FLOAT,
    CPU_CORES_REQUESTED     FLOAT,
    MEM_BYTES_MAX           FLOAT,
    MEM_SAMPLES             NUMBER,
    MEM_BYTES_LIMIT         FLOAT,
    MEM_BYTES_REQUESTED     FLOAT,
    RESTARTS                FLOAT,
    NET_RX_BYTES            FLOAT,
    NET_TX_BYTES            FLOAT,
    TELEMETRY_AVAILABLE     BOOLEAN,
    CONTAINER_NEVER_STARTED BOOLEAN,
    REFRESHED_AT            TIMESTAMP_LTZ
)
COMMENT = 'One row per scheduled dlt Task run, rollups baked in. Maintained by SP_OBS_REFRESH (ops/05). Retention 365d (ops/07).';

-- ---------------------------------------------------------------------------
-- 2. PIPELINE_RUNS: one row per pipeline run, across every target database.
--
-- TARGET_DATABASE holds the uppercase registry stem, matching the
-- TARGET_DATABASE column in DLT_DB.OPS.PIPELINE_REGISTRY that ops/05 reads it
-- from. Same name in both places on purpose: a reader tracing where a value
-- comes from should not have to learn a synonym.
--
-- CPU_SAMPLES and MEM_SAMPLES sit next to CPU_CORES_MAX and MEM_BYTES_MAX
-- deliberately. Metric scrapes are roughly 30 seconds apart and a run lasts a
-- couple of minutes, so a MAX is a sampled reading rather than a peak. The
-- sample count is what tells a consumer how much to trust the number beside it.
-- See the density warning in ops/03.
--
-- ROW_COUNTS and RESOURCES are VARIANT. This is not incidental: dlt normalizes a
-- dict into one child column per key unless the column is typed json, so an
-- untyped ROW_COUNTS arrives as ROW_COUNTS__<resource> columns whose names
-- change with whichever resources happened to run. See the first-load note in
-- ops/05.
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS DLT_DB.OPS.PIPELINE_RUNS (
    TARGET_DATABASE         VARCHAR,        -- uppercase registry stem, e.g. 'DLT'
    PIPELINE                VARCHAR,
    TASK_NAME               VARCHAR,
    QUERY_ID                VARCHAR,        -- the key
    SERVICE_NAME            VARCHAR,
    COMPUTE_POOL            VARCHAR,
    RUN_STARTED_AT          TIMESTAMP_LTZ,
    RUN_ENDED_AT            TIMESTAMP_LTZ,
    DURATION_S              NUMBER,
    CONTAINER_SPAN_S        NUMBER,
    STARTUP_OVERHEAD_S      NUMBER,
    TASK_STATE              VARCHAR,
    DLT_STATUS              VARCHAR,
    OUTCOME_DISAGREES       BOOLEAN,
    DLT_RECORD_MISSING      BOOLEAN,
    ROWS_LOADED             NUMBER,
    ROW_COUNTS              VARIANT,
    LOAD_ID                 VARCHAR,
    RESOURCES               VARIANT,
    ERROR_TEXT              VARCHAR,
    EXIT_STATUS             VARCHAR,
    LOG_LINES               NUMBER,
    ERROR_LINES             NUMBER,
    WARNING_LINES           NUMBER,
    UNPARSED_LINES          NUMBER,
    METRIC_SAMPLES          NUMBER,
    CPU_CORES_MAX           FLOAT,
    CPU_SAMPLES             NUMBER,
    CPU_CORES_LIMIT         FLOAT,
    MEM_BYTES_MAX           FLOAT,
    MEM_SAMPLES             NUMBER,
    MEM_BYTES_REQUESTED     FLOAT,
    RESTARTS                FLOAT,
    TELEMETRY_AVAILABLE     BOOLEAN,
    CONTAINER_NEVER_STARTED BOOLEAN,
    REFRESHED_AT            TIMESTAMP_LTZ
)
COMMENT = 'One row per pipeline run, across all target databases (TARGET_DATABASE = uppercase registry stem). Maintained by SP_OBS_REFRESH (ops/05); read this directly rather than building a view per target. Retention 365d (ops/07).';

-- ---------------------------------------------------------------------------
-- 3. Passthrough view and grants
--
-- V_TASK_RUNS gives consumers a stable name to depend on, so the storage under
-- it can change without touching them. COPY GRANTS preserves existing SELECT
-- grants across a redefinition.
--
-- There is deliberately no V_PIPELINE_RUNS. Consumers read PIPELINE_RUNS
-- directly, because the whole point of the TARGET_DATABASE column is that one
-- table serves every target and a view per target is the thing being avoided.
-- ---------------------------------------------------------------------------
CREATE OR REPLACE VIEW DLT_DB.OPS.V_TASK_RUNS
    COPY GRANTS
    COMMENT = 'Passthrough over DLT_DB.OPS.TASK_RUNS. Refresh logic lives in SP_OBS_REFRESH (ops/05).'
AS
SELECT * FROM DLT_DB.OPS.TASK_RUNS;

GRANT SELECT ON TABLE DLT_DB.OPS.TASK_RUNS     TO ROLE DLT_DEV_ROLE;
GRANT SELECT ON TABLE DLT_DB.OPS.PIPELINE_RUNS TO ROLE DLT_DEV_ROLE;
GRANT SELECT ON VIEW  DLT_DB.OPS.V_TASK_RUNS   TO ROLE DLT_DEV_ROLE;
