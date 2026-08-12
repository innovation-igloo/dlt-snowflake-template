-- =============================================================================
-- ops/07_retention.sql
-- Purpose : Trim DLT_DB.OPS.DLT_EVENTS on a schedule (event tables are NEVER
--           auto-purged by Snowflake), and trim the materialised observability
--           tables on their own, longer, schedules.
-- Run as  : DLT_LOADER_ROLE, which owns all of it and already holds
--           EXECUTE TASK ON ACCOUNT and CREATE TASK ON SCHEMA DLT_DB.OPS from
--           base/02_control_plane.sql.
-- Prereq  : ops/01 through ops/06.
-- Apply   : make setup-ops CONFIRM=1
--
-- DATA_RETENTION_TIME_IN_DAYS DOES NOT DO THIS.
--   That parameter is Time Travel. It governs how far back you can query the
--   table as it used to be, and it deletes nothing. Left alone, an event table
--   grows forever. The cost of this task is negligible and the cost of not
--   having it is unbounded, which is the whole argument.
--
-- THE WEEKLY DELETE IS INVISIBLE TO THE ops/02 AND ops/03 STREAMS ONLY BECAUSE
-- THEY ARE APPEND_ONLY.
--   A standard stream would receive one delete record per trimmed row every
--   Sunday and re-fire OBS_REFRESH to process nothing. That is load-bearing, not
--   stylistic. If anyone ever recreates those streams without APPEND_ONLY, this
--   DELETE is the thing that finds out.
--
-- WHY THESE TASK NAMES AVOID THE DLT_TASK_ PREFIX
--   ops/05 filters task history on that prefix and turns whatever matches into a
--   pipeline row, so a retention task called DLT_TASK_RETENTION would appear in
--   the run summary forever as a pipeline that loads nothing. It is also not
--   managed by generate_tasks.py, so `make tasks-suspend` and `make tasks-apply`
--   would not touch it. Two problems from one naming choice, both silent.
--
-- THE RESUMES AT THE BOTTOM ARE NOT REDUNDANT
--   CREATE OR ALTER TASK leaves a task suspended, and this file is applied by
--   `make setup-ops` with no resume pass behind it. Without the explicit RESUME
--   a task is created and never runs, and nothing anywhere reports that. The
--   tables simply grow.
-- =============================================================================

USE ROLE DLT_LOADER_ROLE;

-- CREATE OR ALTER TASK refuses to touch a started task, so suspend first,
-- always, which is what keeps this file re-applyable.
ALTER TASK IF EXISTS DLT_DB.OPS.DLT_EVENTS_RETENTION SUSPEND;

CREATE OR ALTER TASK DLT_DB.OPS.DLT_EVENTS_RETENTION
    WAREHOUSE = DLT_OPS_WH
    -- Sunday 04:30 UTC, chosen to sit outside the pipeline crons. OBS_RETENTION
    -- below runs at 05:00 so the two trims never contend for DLT_OPS_WH.
    SCHEDULE  = 'USING CRON 30 4 * * 0 UTC'
    COMMENT   = 'Delete DLT_EVENTS rows older than 30 days. Event tables never auto-purge.'
AS
    DELETE FROM DLT_DB.OPS.DLT_EVENTS
    WHERE TIMESTAMP < DATEADD('day', -30, CURRENT_TIMESTAMP());

ALTER TASK DLT_DB.OPS.DLT_EVENTS_RETENTION RESUME;

-- ---------------------------------------------------------------------------
-- Retention for the materialised layer.
--
-- One procedure rather than four tasks: a task per statement would buy nothing
-- but scheduling noise, and a single return string makes the weekly outcome
-- readable in TASK_HISTORY.
--
-- CONVERT_TIMEZONE on the two parsed tables is required, not decorative.
-- EVENT_TS is TIMESTAMP_NTZ holding UTC while CURRENT_TIMESTAMP() is LTZ, so
-- comparing them directly would silently shift the cutoff by the session offset.
-- ---------------------------------------------------------------------------
CREATE OR REPLACE PROCEDURE DLT_DB.OPS.SP_OBS_RETENTION()
RETURNS VARCHAR
LANGUAGE SQL
COMMENT = 'Weekly trim of the materialised observability tables: 90d parsed logs and metrics, 365d run summaries.'
EXECUTE AS CALLER
AS
$$
DECLARE
  logs_n    INTEGER DEFAULT 0;
  metrics_n INTEGER DEFAULT 0;
  tr_n      INTEGER DEFAULT 0;
  pr_n      INTEGER DEFAULT 0;
BEGIN
  DELETE FROM DLT_DB.OPS.LOG_LINES
   WHERE EVENT_TS < DATEADD('day', -90, CONVERT_TIMEZONE('UTC', CURRENT_TIMESTAMP())::TIMESTAMP_NTZ);
  logs_n := SQLROWCOUNT;

  DELETE FROM DLT_DB.OPS.METRIC_SAMPLES
   WHERE EVENT_TS < DATEADD('day', -90, CONVERT_TIMEZONE('UTC', CURRENT_TIMESTAMP())::TIMESTAMP_NTZ);
  metrics_n := SQLROWCOUNT;

  DELETE FROM DLT_DB.OPS.TASK_RUNS
   WHERE RUN_STARTED_AT < DATEADD('day', -365, CURRENT_TIMESTAMP());
  tr_n := SQLROWCOUNT;

  DELETE FROM DLT_DB.OPS.PIPELINE_RUNS
   WHERE RUN_STARTED_AT < DATEADD('day', -365, CURRENT_TIMESTAMP());
  pr_n := SQLROWCOUNT;

  RETURN 'trimmed: log_lines ' || logs_n || ', metric_samples ' || metrics_n
      || ', task_runs ' || tr_n || ', pipeline_runs ' || pr_n;
END;
$$;

ALTER TASK IF EXISTS DLT_DB.OPS.OBS_RETENTION SUSPEND;

CREATE OR ALTER TASK DLT_DB.OPS.OBS_RETENTION
    WAREHOUSE = DLT_OPS_WH
    -- Sunday 05:00 UTC, 30 minutes after the raw event trim.
    SCHEDULE  = 'USING CRON 0 5 * * 0 UTC'
    COMMENT   = 'Weekly trim of LOG_LINES and METRIC_SAMPLES (90d) and TASK_RUNS and PIPELINE_RUNS (365d). Not managed by generate_tasks.py.'
AS
    CALL DLT_DB.OPS.SP_OBS_RETENTION();

ALTER TASK DLT_DB.OPS.OBS_RETENTION RESUME;

-- ---------------------------------------------------------------------------
-- THE RETENTION ASYMMETRY, STATED SO IT IS A DECISION AND NOT A DISCOVERY.
--
--   Raw DLT_EVENTS keeps 30 days; the parsed LOG_LINES and METRIC_SAMPLES keep
--   90. Between day 30 and day 90 a run's lines exist ONLY in the parsed tables:
--   the raw row is gone, and a full rebuild (SP_OBS_REFRESH(TRUE)) can only
--   recover what raw still holds.
--
--   SO REBUILDS ARE LOSSY BEYOND 30 DAYS, and that is accepted: the parsed copy
--   IS the archive. Anyone reaching for FULL_REBUILD to fix a data problem older
--   than a month should know it will delete more than it restores.
--
--   TASK_RUNS and PIPELINE_RUNS keep 365 days, matching what
--   ACCOUNT_USAGE.TASK_HISTORY could reconstruct anyway, so a run older than 90
--   days keeps its outcome, duration and error and loses its log detail.
-- ---------------------------------------------------------------------------
