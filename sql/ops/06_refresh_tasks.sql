-- =============================================================================
-- ops/06_refresh_tasks.sql
-- Purpose : The two tasks that keep the run layer fresh. OBS_REFRESH is
--           triggered by the ops/02 and ops/03 streams; OBS_REFRESH_SWEEP is a
--           4-hourly backstop for the cases that produce no event at all.
-- Run as  : DLT_LOADER_ROLE, which owns them.
-- Prereq  : ops/05 (SP_OBS_REFRESH and SP_OBS_SWEEP must exist).
--           CREATE TASK on this schema and EXECUTE TASK on the account come from
--           base/02_control_plane.sql.
-- Apply   : make setup-ops CONFIRM=1
--
-- TASK NAMES MUST NOT START WITH DLT_TASK_
--   That prefix is how ops/05 recognises a pipeline task, so a task named
--   DLT_TASK_OBS_REFRESH would be merged into TASK_RUNS as though it were a
--   pipeline run, and the observability layer would start reporting on itself.
--   The same constraint applies to the retention tasks in ops/07.
--
-- THESE ARE NOT MANAGED BY generate_tasks.py
--   The per-pipeline tasks are generated from the registry and applied by
--   `make tasks-apply`. These two are fixed infrastructure, applied by
--   `make setup-ops`, and they are not in the registry. Do not expect
--   `make tasks-apply` to create, alter or resume them.
--
-- THE SUSPEND AND RESUME STATEMENTS ARE BOTH REQUIRED
--   A task cannot be altered while running, hence the suspends. And
--   CREATE OR ALTER TASK leaves a task SUSPENDED, so without the resumes at the
--   bottom this file would apply cleanly and then nothing would ever fire. That
--   is a silent failure: every object exists, the tables just stay empty.
--
-- APPLYING THIS FILE IS THE BOOTSTRAP
--   On a first apply the resumes below mean the streams' SHOW_INITIAL_ROWS
--   content triggers the parse within about a minute, and the empty TASK_RUNS
--   watermark makes that same fire run the ACCOUNT_USAGE backfill. There is no
--   separate backfill step to remember.
-- =============================================================================

USE ROLE DLT_LOADER_ROLE;

ALTER TASK IF EXISTS DLT_DB.OPS.OBS_REFRESH_SWEEP SUSPEND;
ALTER TASK IF EXISTS DLT_DB.OPS.OBS_REFRESH SUSPEND;

-- ---------------------------------------------------------------------------
-- 1. The event-driven refresh
--
-- USER_TASK_MINIMUM_TRIGGER_INTERVAL_IN_SECONDS = 60 is the throttle. Without it
-- a burst of container flushes would fire the refresh continuously.
--
-- The OR across both streams matters: metrics flush later than logs, so a run
-- typically arrives as two separate wakeups. Either one is enough to fire, and
-- the procedure drains both streams whichever woke it.
-- ---------------------------------------------------------------------------
CREATE OR ALTER TASK DLT_DB.OPS.OBS_REFRESH
  WAREHOUSE = DLT_OPS_WH
  USER_TASK_MINIMUM_TRIGGER_INTERVAL_IN_SECONDS = 60
  USER_TASK_TIMEOUT_MS = 600000
  COMMENT = 'Event-driven observability refresh: drains the ops/02 and ops/03 streams and re-merges TASK_RUNS and PIPELINE_RUNS. Not managed by generate_tasks.py.'
  WHEN SYSTEM$STREAM_HAS_DATA('DLT_DB.OPS.STREAM_OBS_LOGS')
    OR SYSTEM$STREAM_HAS_DATA('DLT_DB.OPS.STREAM_OBS_METRICS')
AS
  CALL DLT_DB.OPS.SP_OBS_REFRESH();

-- ---------------------------------------------------------------------------
-- 2. The backstop
--
-- The WHEN clause above can only fire when something arrived. Two cases produce
-- nothing to arrive: a container that dies before emitting a line, and a verdict
-- that lands in task-history metadata after the last event flush. This bounds how
-- long either can sit unrecorded.
--
-- Four hours is a deliberate choice, not a default. These cases self-heal on the
-- next fire from ANY pipeline run, so on a busy account the sweep rarely does
-- anything; it exists for the quiet account where nothing else will wake the
-- refresh.
-- ---------------------------------------------------------------------------
CREATE OR ALTER TASK DLT_DB.OPS.OBS_REFRESH_SWEEP
  WAREHOUSE = DLT_OPS_WH
  SCHEDULE  = 'USING CRON 0 */4 * * * UTC'
  COMMENT   = 'Backstop for OBS_REFRESH every 4h: bounds how long a zero-event failure or a stale EXECUTING state can sit unrecorded. Not managed by generate_tasks.py.'
AS
  CALL DLT_DB.OPS.SP_OBS_SWEEP();

-- Not redundant. CREATE OR ALTER TASK leaves a task suspended.
ALTER TASK DLT_DB.OPS.OBS_REFRESH RESUME;
ALTER TASK DLT_DB.OPS.OBS_REFRESH_SWEEP RESUME;

-- ---------------------------------------------------------------------------
-- Verify:
--
--   SHOW TASKS IN SCHEMA DLT_DB.OPS;
--     -> OBS_REFRESH and OBS_REFRESH_SWEEP both state = started
--     -> neither name matches DLT_TASK_%
--
--   -- after a pipeline run, within a couple of minutes:
--   SELECT NAME, STATE, SCHEDULED_TIME, ERROR_MESSAGE
--     FROM TABLE(DLT_DB.INFORMATION_SCHEMA.TASK_HISTORY(
--                  RESULT_LIMIT => 10000))
--    WHERE NAME IN ('OBS_REFRESH', 'OBS_REFRESH_SWEEP')
--    ORDER BY SCHEDULED_TIME DESC;
-- ---------------------------------------------------------------------------
