-- =============================================================================
-- ops/05_refresh.sql
-- Purpose : SP_OBS_REFRESH, which drains the ops/02 and ops/03 streams into the
--           parsed tables and re-merges the ops/04 run tables, plus SP_OBS_SWEEP,
--           the backstop the timed task calls.
-- Run as  : DLT_LOADER_ROLE, which owns both procedures.
-- Prereq  : ops/01 (CREATE PROCEDURE grant, IMPORTED PRIVILEGES for the
--           ACCOUNT_USAGE arm), ops/02 and ops/03 (tables and streams),
--           ops/04 (TASK_RUNS and PIPELINE_RUNS).
-- Apply   : make setup-ops CONFIRM=1
--
-- This is the largest file in the layer by a wide margin, and it is one
-- procedure doing four things. That is a known cost, recorded in the backlog
-- rather than pretended away. It is not split here because every stream read has
-- to stay inside one transaction: reading a stream advances its offset on commit,
-- so a failure partway through separate procedures would lose the log lines the
-- first one already consumed.
--
-- EXECUTE AS CALLER is required. The restriction on metadata table functions
-- (TASK_HISTORY here) applies to owner's-rights procedures, so an owner's-rights
-- version of this cannot read task history at all. A caller's-rights procedure
-- works even when invoked by a task.
--
-- STEPS, IN STRICT ORDER
--   1. Drain each stream through its parse into LOG_LINES and METRIC_SAMPLES.
--      One stream per target, because any DML reading a stream advances the
--      WHOLE offset on commit, WHERE clause notwithstanding.
--   2. MERGE TASK_RUNS from task history. ACCOUNT_USAGE first when needed
--      (bootstrap or stale watermark), live second so live wins on overlap.
--      Rollups recompute wholesale for every run in the merge window: a few
--      hundred rows joined to the parsed tables is trivial, and it makes
--      late-arriving log lines and EXECUTING-to-final transitions
--      self-correcting rather than needing their own code path.
--   3. Loop target databases from PIPELINE_REGISTRY and MERGE PIPELINE_RUNS per
--      target. Each iteration has its own exception handler, so a newly
--      registered target whose _DLT_RUNS does not exist yet cannot fail the
--      refresh for everyone else.
--
-- EMPTY STREAMS ARE NOT A NO-OP. The procedure continues to the merges
-- regardless. The sweep exists precisely to record runs that produced no events,
-- and in that case the merge IS the work.
--
-- FULL_REBUILD => TRUE truncates the parsed tables and recreates both streams
-- with SHOW_INITIAL_ROWS = TRUE, so the drain that follows re-parses the entire
-- event table. Bootstrap and disaster recovery share this one path.
--   SUSPEND OBS_REFRESH BEFORE CALLING IT MANUALLY. A triggered fire racing the
--   rebuild between truncate and drain would double-parse the initial rows.
--
-- THE STREAMS GO STALE AT 14 DAYS (the MAX_DATA_EXTENSION_TIME default; the
-- event table's own Time Travel is 1 day and the streams are what extend it). If
-- OBS_REFRESH is ever suspended for longer: suspend both ops/06 tasks, CALL
-- SP_OBS_REFRESH(TRUE) to recreate the streams and rebuild, then resume.
--
-- TWO TASK-HISTORY SOURCES, BECAUSE NEITHER IS SUFFICIENT ALONE
--   INFORMATION_SCHEMA.TASK_HISTORY: 7 days, no lag. The routine source, every
--   refresh. RESULT_LIMIT => 10000 IS NOT OPTIONAL, because the 100-row default
--   silently truncates.
--   ACCOUNT_USAGE.TASK_HISTORY: 365 days, with up to roughly 45 minutes of lag.
--   Merged only at bootstrap or when the watermark has gone stale, so a gap
--   self-heals without anyone noticing it existed.
--
-- THE PARSE, DOCUMENTED HERE BECAUSE THE PARSE SQL IS HERE
--   FOUR WIRE FORMATS ARRIVE, NOT ONE:
--     dlt           ts|[LEVEL]|pid|tid|logger|file|func:line|msg
--     stdlib        ts LEVEL logger msg          (may carry [pipeline=X])
--     continuation  raw traceback frames, no prefix at all
--     structured    bare msg; severity in RECORD, logger in SCOPE
--   `structured` is snowflake-telemetry-python output: its VALUE has NO prefix
--   because the formatter moved timestamp, level and logger into structured
--   columns. The parse handles it by falling through every regex to raw VALUE.
--   LOG_FORMAT is the parser's own coverage report, so a rise in 'continuation'
--   means a format changed underneath this file.
--
--   SNOWFLAKE REGEX IS POSIX ERE. `(?:...)` is rejected. Bracket classes stand
--   in for escapes throughout: [|] for a pipe, [[] and []] for brackets.
--
--   EXPECT DUPLICATE LOG MESSAGES AND DO NOT DEDUPLICATE THEM HERE. The runner
--   attaches two handlers, so a message can arrive once structured and once as
--   stdlib text. This layer reports what the container actually wrote; a consumer
--   wanting one copy filters on LOG_FORMAT.
-- =============================================================================

USE ROLE DLT_LOADER_ROLE;

CREATE OR REPLACE PROCEDURE DLT_DB.OPS.SP_OBS_REFRESH(FULL_REBUILD BOOLEAN DEFAULT FALSE)
RETURNS VARCHAR
LANGUAGE SQL
COMMENT = 'Drain the ops/02+03 streams into the parsed tables, then re-merge TASK_RUNS and PIPELINE_RUNS. FULL_REBUILD=TRUE re-parses the whole event table (suspend OBS_REFRESH first).'
EXECUTE AS CALLER
AS
$$
DECLARE
  logs_n     INTEGER DEFAULT 0;
  metrics_n  INTEGER DEFAULT 0;
  runs_n     INTEGER DEFAULT 0;
  targets_ok  INTEGER DEFAULT 0;
  targets_err INTEGER DEFAULT 0;
  err_note   VARCHAR DEFAULT '';
  use_hist   BOOLEAN;
  win_days   INTEGER;
  wm         TIMESTAMP_LTZ;
  merge_sql  VARCHAR;
  probe_sql  VARCHAR;
  -- Either 'r.SERVICE_NAME' or a NULL literal for the select list, and either the
  -- matching GROUP BY fragment or nothing. Decided per target; see the probe in
  -- the loop. Two variables because a literal cannot be grouped by.
  svc_col    VARCHAR;
  svc_group  VARCHAR;
  -- Every ENABLED target, with no exclusions. The reference this was ported
  -- from carried `AND TARGET_DATABASE <> 'DLT'` to skip a control-plane
  -- placeholder; in this template DLT is a real target (DLT_PROD_DB) and is
  -- usually the ONLY one, so that predicate excluded the entire fleet.
  targets CURSOR FOR
    SELECT TARGET_DATABASE AS STEM
    FROM DLT_DB.OPS.PIPELINE_REGISTRY
    WHERE ENABLED
    GROUP BY TARGET_DATABASE;
BEGIN

  IF (FULL_REBUILD) THEN
    -- Derived data only; the raw event table is never touched. OR REPLACE on the
    -- streams deliberately re-arms SHOW_INITIAL_ROWS: the next drain below IS the
    -- full re-parse.
    TRUNCATE TABLE DLT_DB.OPS.LOG_LINES;
    TRUNCATE TABLE DLT_DB.OPS.METRIC_SAMPLES;
    CREATE OR REPLACE STREAM DLT_DB.OPS.STREAM_OBS_LOGS
      ON EVENT TABLE DLT_DB.OPS.DLT_EVENTS APPEND_ONLY = TRUE SHOW_INITIAL_ROWS = TRUE
      COMMENT = 'Feeds the log-line parse in SP_OBS_REFRESH. One stream per consumer; ops/03 has its own. Never OR REPLACE casually: SHOW_INITIAL_ROWS re-arms.';
    CREATE OR REPLACE STREAM DLT_DB.OPS.STREAM_OBS_METRICS
      ON EVENT TABLE DLT_DB.OPS.DLT_EVENTS APPEND_ONLY = TRUE SHOW_INITIAL_ROWS = TRUE
      COMMENT = 'Feeds the metric decode in SP_OBS_REFRESH. One stream per consumer; ops/02 has its own. Never OR REPLACE casually: SHOW_INITIAL_ROWS re-arms.';
  END IF;

  -- -------------------------------------------------------------------------
  -- Step 1a: log lines. This INSERT is the stream consumption for
  -- STREAM_OBS_LOGS; the WHERE discards non-Job and non-LOG rows FOREVER (they
  -- remain readable in the raw table for its 30 days). Deliberate parity with
  -- the old view's filters.
  -- -------------------------------------------------------------------------
  INSERT INTO DLT_DB.OPS.LOG_LINES
    (EVENT_TS, QUERY_ID, SERVICE_NAME, CONTAINER_NAME, LOG_FORMAT,
     SEVERITY, LOGGER_NAME, PIPELINE, MESSAGE, RAW_LINE)
  SELECT
    e.TIMESTAMP,
    e.RESOURCE_ATTRIBUTES:"snow.query.id"::string,
    e.RESOURCE_ATTRIBUTES:"snow.service.name"::string,
    e.RESOURCE_ATTRIBUTES:"snow.service.container.name"::string,

    -- Which of the four shapes this line arrived in (see file header).
    CASE
        WHEN e.RECORD:severity_text IS NOT NULL                                THEN 'structured'
        WHEN e.VALUE::string RLIKE '^[0-9-]{10} [0-9:]{8},[0-9]{3}[|].*'       THEN 'dlt'
        WHEN e.VALUE::string RLIKE '^[0-9-]{10} [0-9:]{8},[0-9]{3} [A-Z]+ .*'  THEN 'stdlib'
        ELSE 'continuation'
    END,

    -- Structured value first: authoritative when present. The regexes carry the
    -- other 97%, so they are the primary path and not a fallback.
    COALESCE(
        e.RECORD:severity_text::string,
        REGEXP_SUBSTR(e.VALUE::string,
            '^[0-9-]{10} [0-9:]{8},[0-9]{3}[|][[]([A-Z]+)[]]', 1, 1, 'e', 1),
        REGEXP_SUBSTR(e.VALUE::string,
            '^[0-9-]{10} [0-9:]{8},[0-9]{3} ([A-Z]+) ',        1, 1, 'e', 1)
    ),

    COALESCE(
        e.SCOPE:name::string,
        REGEXP_SUBSTR(e.VALUE::string,
            '^[0-9-]{10} [0-9:]{8},[0-9]{3}[|][[][A-Z]+[]][|][0-9]+[|][0-9]+[|]([A-Za-z0-9_.]+)[|]',
            1, 1, 'e', 1),
        REGEXP_SUBSTR(e.VALUE::string,
            '^[0-9-]{10} [0-9:]{8},[0-9]{3} [A-Z]+ ([A-Za-z0-9_.]+) ',
            1, 1, 'e', 1)
    ),

    -- Sparse by nature: only our own adapter emits the pipeline field; NULLIF
    -- strips the '-' placeholder. Cross-check, not the key; QUERY_ID is the key.
    NULLIF(
        COALESCE(
            e.RECORD_ATTRIBUTES:"pipeline"::string,
            REGEXP_SUBSTR(e.VALUE::string, '[[]pipeline=([A-Za-z0-9_]+)[]]', 1, 1, 'e', 1)
        ), '-'),

    -- Message with its prefix removed: dlt form split on the seventh pipe, 'es'
    -- flags so wrapped lines are not truncated. Final COALESCE arm returns VALUE
    -- unchanged, correct for structured (already bare) and continuation (raw
    -- traceback frame) rows alike.
    REGEXP_REPLACE(
        COALESCE(
            REGEXP_SUBSTR(e.VALUE::string,
                '^[^|]*[|][^|]*[|][^|]*[|][^|]*[|][^|]*[|][^|]*[|][^|]*[|](.*)$',
                1, 1, 'es', 1),
            REGEXP_SUBSTR(e.VALUE::string,
                '^[0-9-]{10} [0-9:]{8},[0-9]{3} [A-Z]+ [A-Za-z0-9_.]+ (.*)$',
                1, 1, 'es', 1),
            e.VALUE::string
        ),
        '^[[]pipeline=[A-Za-z0-9_]+[]] ', ''
    ),

    e.VALUE::string
  FROM DLT_DB.OPS.STREAM_OBS_LOGS e
  WHERE e.RECORD_TYPE = 'LOG'
    AND e.RESOURCE_ATTRIBUTES:"snow.service.type"::string = 'Job';
  logs_n := SQLROWCOUNT;

  -- -------------------------------------------------------------------------
  -- Step 1b: metric samples. Consumes STREAM_OBS_METRICS. METRIC_GROUP ordering
  -- is significant: limit/requested suffixes must match system_limits BEFORE the
  -- generic container.% prefix.
  -- -------------------------------------------------------------------------
  INSERT INTO DLT_DB.OPS.METRIC_SAMPLES
    (EVENT_TS, QUERY_ID, SERVICE_NAME, COMPUTE_POOL, NODE_INSTANCE_FAMILY, NODE_ID,
     METRIC_NAME, METRIC_VALUE, METRIC_UNIT, METRIC_TYPE, METRIC_DESCRIPTION, METRIC_GROUP)
  SELECT
    e.TIMESTAMP,
    e.RESOURCE_ATTRIBUTES:"snow.query.id"::string,
    e.RESOURCE_ATTRIBUTES:"snow.service.name"::string,
    e.RESOURCE_ATTRIBUTES:"snow.compute_pool.name"::string,
    e.RESOURCE_ATTRIBUTES:"snow.compute_pool.node.instance_family"::string,
    e.RESOURCE_ATTRIBUTES:"snow.compute_pool.node.id"::string,
    e.RECORD:metric.name::string,
    e.VALUE::float,
    e.RECORD:metric.unit::string,
    e.RECORD:metric_type::string,
    e.RECORD:metric.description::string,
    CASE
        WHEN e.RECORD:metric.name::string LIKE 'network.%'          THEN 'network'
        WHEN e.RECORD:metric.name::string LIKE 'volume.%'           THEN 'storage'
        WHEN e.RECORD:metric.name::string LIKE '%.limit'
          OR e.RECORD:metric.name::string LIKE '%.requested'
          OR e.RECORD:metric.name::string LIKE '%.capacity'         THEN 'system_limits'
        WHEN e.RECORD:metric.name::string LIKE 'container.state.%'
          OR e.RECORD:metric.name::string = 'container.restarts'    THEN 'status'
        WHEN e.RECORD:metric.name::string LIKE 'container.%'        THEN 'system'
        ELSE 'other'
    END
  FROM DLT_DB.OPS.STREAM_OBS_METRICS e
  WHERE e.RECORD_TYPE = 'METRIC'
    AND e.RESOURCE_ATTRIBUTES:"snow.service.type"::string = 'Job';
  metrics_n := SQLROWCOUNT;

  -- -------------------------------------------------------------------------
  -- Step 2: TASK_RUNS. The watermark decides whether ACCOUNT_USAGE is needed:
  -- NULL (bootstrap) or >6 days old (OBS tasks were suspended while pipelines
  -- kept running; runs would otherwise age past the live function's 7-day
  -- window and vanish unrecorded).
  -- -------------------------------------------------------------------------
  wm := (SELECT MAX(RUN_STARTED_AT) FROM DLT_DB.OPS.TASK_RUNS);
  use_hist := (FULL_REBUILD OR wm IS NULL OR wm < DATEADD('day', -6, CURRENT_TIMESTAMP()));
  win_days := IFF(use_hist, 400, 7);

  IF (use_hist) THEN
    -- ACCOUNT_USAGE arm, bootstrap/gap only. Same shape as the live merge below
    -- (duplicated deliberately: one readable statement each beats a shared
    -- string assembled at run time). Runs FIRST so the live merge wins overlap.
    MERGE INTO DLT_DB.OPS.TASK_RUNS tr
    USING (
      WITH th AS (
        SELECT 'account_usage' AS HISTORY_SOURCE,
               NAME, QUERY_ID, STATE, SCHEDULED_TIME,
               QUERY_START_TIME, COMPLETED_TIME, ERROR_MESSAGE
        FROM SNOWFLAKE.ACCOUNT_USAGE.TASK_HISTORY
        WHERE DATABASE_NAME = 'DLT_DB'
          AND NAME ILIKE 'DLT\_TASK\_%' ESCAPE '\\'
          AND QUERY_START_TIME IS NOT NULL
          AND QUERY_START_TIME >= DATEADD('day', -400, CURRENT_TIMESTAMP())
        QUALIFY ROW_NUMBER() OVER (PARTITION BY QUERY_ID ORDER BY SCHEDULED_TIME DESC) = 1
      ),
      w AS (
        SELECT LEAST(
          COALESCE((SELECT MIN(EVENT_TS) FROM DLT_DB.OPS.LOG_LINES),      '9999-01-01'::TIMESTAMP_NTZ),
          COALESCE((SELECT MIN(EVENT_TS) FROM DLT_DB.OPS.METRIC_SAMPLES), '9999-01-01'::TIMESTAMP_NTZ)
        ) AS TELEMETRY_FROM
      ),
      logs AS (
        SELECT QUERY_ID,
               MIN(EVENT_TS) AS FIRST_LOG_AT, MAX(EVENT_TS) AS LAST_LOG_AT,
               COUNT(*) AS LOG_LINES,
               COUNT_IF(SEVERITY = 'ERROR') AS ERROR_LINES,
               COUNT_IF(SEVERITY IN ('WARNING', 'WARN')) AS WARNING_LINES,
               COUNT_IF(LOG_FORMAT = 'continuation') AS UNPARSED_LINES,
               MAX(PIPELINE) AS PIPELINE_FROM_LOG,
               MAX(SERVICE_NAME) AS SERVICE_NAME
        FROM DLT_DB.OPS.LOG_LINES
        WHERE QUERY_ID IN (SELECT QUERY_ID FROM th)
        GROUP BY QUERY_ID
      ),
      m AS (
        SELECT QUERY_ID,
               MAX(COMPUTE_POOL) AS COMPUTE_POOL,
               MAX(NODE_INSTANCE_FAMILY) AS NODE_INSTANCE_FAMILY,
               COUNT(*) AS METRIC_SAMPLES,
               MAX(IFF(METRIC_NAME = 'container.cpu.usage',        METRIC_VALUE, NULL)) AS CPU_CORES_MAX,
               COUNT_IF(METRIC_NAME = 'container.cpu.usage')                            AS CPU_SAMPLES,
               MAX(IFF(METRIC_NAME = 'container.cpu.limit',        METRIC_VALUE, NULL)) AS CPU_CORES_LIMIT,
               MAX(IFF(METRIC_NAME = 'container.cpu.requested',    METRIC_VALUE, NULL)) AS CPU_CORES_REQUESTED,
               MAX(IFF(METRIC_NAME = 'container.memory.usage',     METRIC_VALUE, NULL)) AS MEM_BYTES_MAX,
               COUNT_IF(METRIC_NAME = 'container.memory.usage')                         AS MEM_SAMPLES,
               MAX(IFF(METRIC_NAME = 'container.memory.limit',     METRIC_VALUE, NULL)) AS MEM_BYTES_LIMIT,
               MAX(IFF(METRIC_NAME = 'container.memory.requested', METRIC_VALUE, NULL)) AS MEM_BYTES_REQUESTED,
               MAX(IFF(METRIC_NAME = 'container.restarts',         METRIC_VALUE, NULL)) AS RESTARTS,
               SUM(IFF(METRIC_NAME = 'network.egress.received.bytes',    METRIC_VALUE, 0)) AS NET_RX_BYTES,
               SUM(IFF(METRIC_NAME = 'network.egress.transmitted.bytes', METRIC_VALUE, 0)) AS NET_TX_BYTES
        FROM DLT_DB.OPS.METRIC_SAMPLES
        WHERE QUERY_ID IN (SELECT QUERY_ID FROM th)
        GROUP BY QUERY_ID
      )
      SELECT
        LOWER(REGEXP_SUBSTR(th.NAME, '^DLT_TASK_(.*)$', 1, 1, 'e', 1)) AS PIPELINE,
        th.NAME AS TASK_NAME, th.QUERY_ID, logs.SERVICE_NAME,
        m.COMPUTE_POOL, m.NODE_INSTANCE_FAMILY, th.HISTORY_SOURCE,
        th.STATE, th.ERROR_MESSAGE AS TASK_ERROR_MESSAGE,
        REGEXP_SUBSTR(th.ERROR_MESSAGE, 'Exited with status: ([A-Z]+)', 1, 1, 'e', 1) AS EXIT_STATUS,
        th.SCHEDULED_TIME, th.QUERY_START_TIME AS RUN_STARTED_AT, th.COMPLETED_TIME AS RUN_ENDED_AT,
        DATEDIFF('second', th.QUERY_START_TIME, th.COMPLETED_TIME) AS DURATION_S,
        DATEDIFF('second', logs.FIRST_LOG_AT, logs.LAST_LOG_AT)    AS CONTAINER_SPAN_S,
        DATEDIFF('second', th.QUERY_START_TIME, th.COMPLETED_TIME)
          - DATEDIFF('second', logs.FIRST_LOG_AT, logs.LAST_LOG_AT) AS STARTUP_OVERHEAD_S,
        logs.LOG_LINES, logs.ERROR_LINES, logs.WARNING_LINES, logs.UNPARSED_LINES, logs.PIPELINE_FROM_LOG,
        m.METRIC_SAMPLES, m.CPU_CORES_MAX, m.CPU_SAMPLES, m.CPU_CORES_LIMIT, m.CPU_CORES_REQUESTED,
        m.MEM_BYTES_MAX, m.MEM_SAMPLES, m.MEM_BYTES_LIMIT, m.MEM_BYTES_REQUESTED,
        m.RESTARTS, m.NET_RX_BYTES, m.NET_TX_BYTES,
        -- THE CONVERT_TIMEZONE IS LOAD BEARING AND ITS ABSENCE FAILS QUIETLY.
        -- EVENT_TS is TIMESTAMP_NTZ holding UTC; QUERY_START_TIME is LTZ.
        -- Compared directly, the NTZ boundary is read in the session timezone
        -- and lands hours off; every run then reports TELEMETRY_AVAILABLE =
        -- FALSE, including ones sitting on hundreds of log lines. Nothing errors.
        (CONVERT_TIMEZONE('UTC', th.QUERY_START_TIME)::TIMESTAMP_NTZ >= w.TELEMETRY_FROM)
          AS TELEMETRY_AVAILABLE,
        -- Gated on COMPLETED_TIME: an EXECUTING run has no logs YET, which is
        -- not the same finding as a container that never came up. The old view
        -- flashed TRUE for one cycle here; the table version should not store it.
        (CONVERT_TIMEZONE('UTC', th.QUERY_START_TIME)::TIMESTAMP_NTZ >= w.TELEMETRY_FROM
          AND logs.QUERY_ID IS NULL AND th.COMPLETED_TIME IS NOT NULL)
          AS CONTAINER_NEVER_STARTED
      FROM th
      CROSS JOIN w
      LEFT JOIN logs ON logs.QUERY_ID = th.QUERY_ID
      LEFT JOIN m    ON m.QUERY_ID    = th.QUERY_ID
    ) s
    ON tr.QUERY_ID = s.QUERY_ID
    WHEN MATCHED THEN UPDATE SET
      PIPELINE = s.PIPELINE, TASK_NAME = s.TASK_NAME, SERVICE_NAME = s.SERVICE_NAME,
      COMPUTE_POOL = s.COMPUTE_POOL, NODE_INSTANCE_FAMILY = s.NODE_INSTANCE_FAMILY,
      HISTORY_SOURCE = s.HISTORY_SOURCE, STATE = s.STATE,
      TASK_ERROR_MESSAGE = s.TASK_ERROR_MESSAGE, EXIT_STATUS = s.EXIT_STATUS,
      SCHEDULED_TIME = s.SCHEDULED_TIME, RUN_STARTED_AT = s.RUN_STARTED_AT,
      RUN_ENDED_AT = s.RUN_ENDED_AT, DURATION_S = s.DURATION_S,
      CONTAINER_SPAN_S = s.CONTAINER_SPAN_S, STARTUP_OVERHEAD_S = s.STARTUP_OVERHEAD_S,
      LOG_LINES = s.LOG_LINES, ERROR_LINES = s.ERROR_LINES,
      WARNING_LINES = s.WARNING_LINES, UNPARSED_LINES = s.UNPARSED_LINES,
      PIPELINE_FROM_LOG = s.PIPELINE_FROM_LOG, METRIC_SAMPLES = s.METRIC_SAMPLES,
      CPU_CORES_MAX = s.CPU_CORES_MAX, CPU_SAMPLES = s.CPU_SAMPLES,
      CPU_CORES_LIMIT = s.CPU_CORES_LIMIT, CPU_CORES_REQUESTED = s.CPU_CORES_REQUESTED,
      MEM_BYTES_MAX = s.MEM_BYTES_MAX, MEM_SAMPLES = s.MEM_SAMPLES,
      MEM_BYTES_LIMIT = s.MEM_BYTES_LIMIT, MEM_BYTES_REQUESTED = s.MEM_BYTES_REQUESTED,
      RESTARTS = s.RESTARTS, NET_RX_BYTES = s.NET_RX_BYTES, NET_TX_BYTES = s.NET_TX_BYTES,
      TELEMETRY_AVAILABLE = s.TELEMETRY_AVAILABLE,
      CONTAINER_NEVER_STARTED = s.CONTAINER_NEVER_STARTED,
      REFRESHED_AT = CURRENT_TIMESTAMP()
    WHEN NOT MATCHED THEN INSERT
      (PIPELINE, TASK_NAME, QUERY_ID, SERVICE_NAME, COMPUTE_POOL, NODE_INSTANCE_FAMILY,
       HISTORY_SOURCE, STATE, TASK_ERROR_MESSAGE, EXIT_STATUS, SCHEDULED_TIME,
       RUN_STARTED_AT, RUN_ENDED_AT, DURATION_S, CONTAINER_SPAN_S, STARTUP_OVERHEAD_S,
       LOG_LINES, ERROR_LINES, WARNING_LINES, UNPARSED_LINES, PIPELINE_FROM_LOG,
       METRIC_SAMPLES, CPU_CORES_MAX, CPU_SAMPLES, CPU_CORES_LIMIT, CPU_CORES_REQUESTED,
       MEM_BYTES_MAX, MEM_SAMPLES, MEM_BYTES_LIMIT, MEM_BYTES_REQUESTED,
       RESTARTS, NET_RX_BYTES, NET_TX_BYTES, TELEMETRY_AVAILABLE, CONTAINER_NEVER_STARTED,
       REFRESHED_AT)
    VALUES
      (s.PIPELINE, s.TASK_NAME, s.QUERY_ID, s.SERVICE_NAME, s.COMPUTE_POOL, s.NODE_INSTANCE_FAMILY,
       s.HISTORY_SOURCE, s.STATE, s.TASK_ERROR_MESSAGE, s.EXIT_STATUS, s.SCHEDULED_TIME,
       s.RUN_STARTED_AT, s.RUN_ENDED_AT, s.DURATION_S, s.CONTAINER_SPAN_S, s.STARTUP_OVERHEAD_S,
       s.LOG_LINES, s.ERROR_LINES, s.WARNING_LINES, s.UNPARSED_LINES, s.PIPELINE_FROM_LOG,
       s.METRIC_SAMPLES, s.CPU_CORES_MAX, s.CPU_SAMPLES, s.CPU_CORES_LIMIT, s.CPU_CORES_REQUESTED,
       s.MEM_BYTES_MAX, s.MEM_SAMPLES, s.MEM_BYTES_LIMIT, s.MEM_BYTES_REQUESTED,
       s.RESTARTS, s.NET_RX_BYTES, s.NET_TX_BYTES, s.TELEMETRY_AVAILABLE, s.CONTAINER_NEVER_STARTED,
       CURRENT_TIMESTAMP());
  END IF;

  -- Live arm, every refresh. RESULT_LIMIT default of 100 silently truncates;
  -- 10000 is the maximum the function accepts. Identical shape to the arm above.
  MERGE INTO DLT_DB.OPS.TASK_RUNS tr
  USING (
    WITH th AS (
      SELECT 'live' AS HISTORY_SOURCE,
             NAME, QUERY_ID, STATE, SCHEDULED_TIME,
             QUERY_START_TIME, COMPLETED_TIME, ERROR_MESSAGE
      FROM TABLE(DLT_DB.INFORMATION_SCHEMA.TASK_HISTORY(RESULT_LIMIT => 10000))
      WHERE NAME ILIKE 'DLT\_TASK\_%' ESCAPE '\\'
        AND QUERY_START_TIME IS NOT NULL
      QUALIFY ROW_NUMBER() OVER (PARTITION BY QUERY_ID ORDER BY SCHEDULED_TIME DESC) = 1
    ),
    w AS (
      SELECT LEAST(
        COALESCE((SELECT MIN(EVENT_TS) FROM DLT_DB.OPS.LOG_LINES),      '9999-01-01'::TIMESTAMP_NTZ),
        COALESCE((SELECT MIN(EVENT_TS) FROM DLT_DB.OPS.METRIC_SAMPLES), '9999-01-01'::TIMESTAMP_NTZ)
      ) AS TELEMETRY_FROM
    ),
    logs AS (
      SELECT QUERY_ID,
             MIN(EVENT_TS) AS FIRST_LOG_AT, MAX(EVENT_TS) AS LAST_LOG_AT,
             COUNT(*) AS LOG_LINES,
             COUNT_IF(SEVERITY = 'ERROR') AS ERROR_LINES,
             COUNT_IF(SEVERITY IN ('WARNING', 'WARN')) AS WARNING_LINES,
             COUNT_IF(LOG_FORMAT = 'continuation') AS UNPARSED_LINES,
             MAX(PIPELINE) AS PIPELINE_FROM_LOG,
             MAX(SERVICE_NAME) AS SERVICE_NAME
      FROM DLT_DB.OPS.LOG_LINES
      WHERE QUERY_ID IN (SELECT QUERY_ID FROM th)
      GROUP BY QUERY_ID
    ),
    m AS (
      SELECT QUERY_ID,
             MAX(COMPUTE_POOL) AS COMPUTE_POOL,
             MAX(NODE_INSTANCE_FAMILY) AS NODE_INSTANCE_FAMILY,
             COUNT(*) AS METRIC_SAMPLES,
             MAX(IFF(METRIC_NAME = 'container.cpu.usage',        METRIC_VALUE, NULL)) AS CPU_CORES_MAX,
             COUNT_IF(METRIC_NAME = 'container.cpu.usage')                            AS CPU_SAMPLES,
             MAX(IFF(METRIC_NAME = 'container.cpu.limit',        METRIC_VALUE, NULL)) AS CPU_CORES_LIMIT,
             MAX(IFF(METRIC_NAME = 'container.cpu.requested',    METRIC_VALUE, NULL)) AS CPU_CORES_REQUESTED,
             MAX(IFF(METRIC_NAME = 'container.memory.usage',     METRIC_VALUE, NULL)) AS MEM_BYTES_MAX,
             COUNT_IF(METRIC_NAME = 'container.memory.usage')                         AS MEM_SAMPLES,
             MAX(IFF(METRIC_NAME = 'container.memory.limit',     METRIC_VALUE, NULL)) AS MEM_BYTES_LIMIT,
             MAX(IFF(METRIC_NAME = 'container.memory.requested', METRIC_VALUE, NULL)) AS MEM_BYTES_REQUESTED,
             MAX(IFF(METRIC_NAME = 'container.restarts',         METRIC_VALUE, NULL)) AS RESTARTS,
             SUM(IFF(METRIC_NAME = 'network.egress.received.bytes',    METRIC_VALUE, 0)) AS NET_RX_BYTES,
             SUM(IFF(METRIC_NAME = 'network.egress.transmitted.bytes', METRIC_VALUE, 0)) AS NET_TX_BYTES
      FROM DLT_DB.OPS.METRIC_SAMPLES
      WHERE QUERY_ID IN (SELECT QUERY_ID FROM th)
      GROUP BY QUERY_ID
    )
    SELECT
      LOWER(REGEXP_SUBSTR(th.NAME, '^DLT_TASK_(.*)$', 1, 1, 'e', 1)) AS PIPELINE,
      th.NAME AS TASK_NAME, th.QUERY_ID, logs.SERVICE_NAME,
      m.COMPUTE_POOL, m.NODE_INSTANCE_FAMILY, th.HISTORY_SOURCE,
      th.STATE, th.ERROR_MESSAGE AS TASK_ERROR_MESSAGE,
      REGEXP_SUBSTR(th.ERROR_MESSAGE, 'Exited with status: ([A-Z]+)', 1, 1, 'e', 1) AS EXIT_STATUS,
      th.SCHEDULED_TIME, th.QUERY_START_TIME AS RUN_STARTED_AT, th.COMPLETED_TIME AS RUN_ENDED_AT,
      DATEDIFF('second', th.QUERY_START_TIME, th.COMPLETED_TIME) AS DURATION_S,
      DATEDIFF('second', logs.FIRST_LOG_AT, logs.LAST_LOG_AT)    AS CONTAINER_SPAN_S,
      DATEDIFF('second', th.QUERY_START_TIME, th.COMPLETED_TIME)
        - DATEDIFF('second', logs.FIRST_LOG_AT, logs.LAST_LOG_AT) AS STARTUP_OVERHEAD_S,
      logs.LOG_LINES, logs.ERROR_LINES, logs.WARNING_LINES, logs.UNPARSED_LINES, logs.PIPELINE_FROM_LOG,
      m.METRIC_SAMPLES, m.CPU_CORES_MAX, m.CPU_SAMPLES, m.CPU_CORES_LIMIT, m.CPU_CORES_REQUESTED,
      m.MEM_BYTES_MAX, m.MEM_SAMPLES, m.MEM_BYTES_LIMIT, m.MEM_BYTES_REQUESTED,
      m.RESTARTS, m.NET_RX_BYTES, m.NET_TX_BYTES,
      -- Same load-bearing CONVERT_TIMEZONE as the arm above; see comment there.
      (CONVERT_TIMEZONE('UTC', th.QUERY_START_TIME)::TIMESTAMP_NTZ >= w.TELEMETRY_FROM)
        AS TELEMETRY_AVAILABLE,
      (CONVERT_TIMEZONE('UTC', th.QUERY_START_TIME)::TIMESTAMP_NTZ >= w.TELEMETRY_FROM
        AND logs.QUERY_ID IS NULL AND th.COMPLETED_TIME IS NOT NULL)
        AS CONTAINER_NEVER_STARTED
    FROM th
    CROSS JOIN w
    LEFT JOIN logs ON logs.QUERY_ID = th.QUERY_ID
    LEFT JOIN m    ON m.QUERY_ID    = th.QUERY_ID
  ) s
  ON tr.QUERY_ID = s.QUERY_ID
  WHEN MATCHED THEN UPDATE SET
    PIPELINE = s.PIPELINE, TASK_NAME = s.TASK_NAME, SERVICE_NAME = s.SERVICE_NAME,
    COMPUTE_POOL = s.COMPUTE_POOL, NODE_INSTANCE_FAMILY = s.NODE_INSTANCE_FAMILY,
    HISTORY_SOURCE = s.HISTORY_SOURCE, STATE = s.STATE,
    TASK_ERROR_MESSAGE = s.TASK_ERROR_MESSAGE, EXIT_STATUS = s.EXIT_STATUS,
    SCHEDULED_TIME = s.SCHEDULED_TIME, RUN_STARTED_AT = s.RUN_STARTED_AT,
    RUN_ENDED_AT = s.RUN_ENDED_AT, DURATION_S = s.DURATION_S,
    CONTAINER_SPAN_S = s.CONTAINER_SPAN_S, STARTUP_OVERHEAD_S = s.STARTUP_OVERHEAD_S,
    LOG_LINES = s.LOG_LINES, ERROR_LINES = s.ERROR_LINES,
    WARNING_LINES = s.WARNING_LINES, UNPARSED_LINES = s.UNPARSED_LINES,
    PIPELINE_FROM_LOG = s.PIPELINE_FROM_LOG, METRIC_SAMPLES = s.METRIC_SAMPLES,
    CPU_CORES_MAX = s.CPU_CORES_MAX, CPU_SAMPLES = s.CPU_SAMPLES,
    CPU_CORES_LIMIT = s.CPU_CORES_LIMIT, CPU_CORES_REQUESTED = s.CPU_CORES_REQUESTED,
    MEM_BYTES_MAX = s.MEM_BYTES_MAX, MEM_SAMPLES = s.MEM_SAMPLES,
    MEM_BYTES_LIMIT = s.MEM_BYTES_LIMIT, MEM_BYTES_REQUESTED = s.MEM_BYTES_REQUESTED,
    RESTARTS = s.RESTARTS, NET_RX_BYTES = s.NET_RX_BYTES, NET_TX_BYTES = s.NET_TX_BYTES,
    TELEMETRY_AVAILABLE = s.TELEMETRY_AVAILABLE,
    CONTAINER_NEVER_STARTED = s.CONTAINER_NEVER_STARTED,
    REFRESHED_AT = CURRENT_TIMESTAMP()
  WHEN NOT MATCHED THEN INSERT
    (PIPELINE, TASK_NAME, QUERY_ID, SERVICE_NAME, COMPUTE_POOL, NODE_INSTANCE_FAMILY,
     HISTORY_SOURCE, STATE, TASK_ERROR_MESSAGE, EXIT_STATUS, SCHEDULED_TIME,
     RUN_STARTED_AT, RUN_ENDED_AT, DURATION_S, CONTAINER_SPAN_S, STARTUP_OVERHEAD_S,
     LOG_LINES, ERROR_LINES, WARNING_LINES, UNPARSED_LINES, PIPELINE_FROM_LOG,
     METRIC_SAMPLES, CPU_CORES_MAX, CPU_SAMPLES, CPU_CORES_LIMIT, CPU_CORES_REQUESTED,
     MEM_BYTES_MAX, MEM_SAMPLES, MEM_BYTES_LIMIT, MEM_BYTES_REQUESTED,
     RESTARTS, NET_RX_BYTES, NET_TX_BYTES, TELEMETRY_AVAILABLE, CONTAINER_NEVER_STARTED,
     REFRESHED_AT)
  VALUES
    (s.PIPELINE, s.TASK_NAME, s.QUERY_ID, s.SERVICE_NAME, s.COMPUTE_POOL, s.NODE_INSTANCE_FAMILY,
     s.HISTORY_SOURCE, s.STATE, s.TASK_ERROR_MESSAGE, s.EXIT_STATUS, s.SCHEDULED_TIME,
     s.RUN_STARTED_AT, s.RUN_ENDED_AT, s.DURATION_S, s.CONTAINER_SPAN_S, s.STARTUP_OVERHEAD_S,
     s.LOG_LINES, s.ERROR_LINES, s.WARNING_LINES, s.UNPARSED_LINES, s.PIPELINE_FROM_LOG,
     s.METRIC_SAMPLES, s.CPU_CORES_MAX, s.CPU_SAMPLES, s.CPU_CORES_LIMIT, s.CPU_CORES_REQUESTED,
     s.MEM_BYTES_MAX, s.MEM_SAMPLES, s.MEM_BYTES_LIMIT, s.MEM_BYTES_REQUESTED,
     s.RESTARTS, s.NET_RX_BYTES, s.NET_TX_BYTES, s.TELEMETRY_AVAILABLE, s.CONTAINER_NEVER_STARTED,
     CURRENT_TIMESTAMP());
  runs_n := SQLROWCOUNT;

  -- -------------------------------------------------------------------------
  -- Step 3: PIPELINE_RUNS, one MERGE per target database, discovered at run time.
  -- EXECUTE IMMEDIATE because the database name is composed per iteration
  -- because the database name is composed per iteration.
  --
  -- HOW A RUN ROW IS MATCHED TO ITS TASK RUN. Two arms, mutually exclusive:
  -- SERVICE_NAME equality where both sides have it, and the timestamp window
  -- otherwise. See the comment at the join itself for why both exist.
  --
  -- The QUALIFY is NOT optional. A MERGE source with two rows for one QUERY_ID
  -- throws "Duplicate row detected" and fails the whole refresh, so a
  -- double-match is not a tolerable extra row here the way it would be in a view.
  --
  -- Two different history boundaries: DLT_RECORD_MISSING guards on THIS
  -- database's MIN(FINISHED_AT), never on the telemetry boundary (they are a
  -- week apart and using the wrong one silently blanks the column).
  -- -------------------------------------------------------------------------
  FOR tgt IN targets DO
    BEGIN
      -- DOES THIS TARGET'S _DLT_RUNS HAVE SERVICE_NAME YET?
      --
      -- observability.py stamps SNOWFLAKE_SERVICE_NAME onto each run row, and the
      -- join below prefers it over the timestamp window. But _DLT_RUNS is created
      -- by dlt on the first run, not by DDL, so its column set reflects WHICHEVER
      -- IMAGE last wrote to it. An account running a container built before that
      -- field was added has a table without the column, and a bare
      -- `r.SERVICE_NAME` fails the whole merge with `invalid identifier`.
      --
      -- That is not hypothetical: it is exactly what happened when this SQL was
      -- applied to an account whose image predated the change. Probing costs one
      -- cheap INFORMATION_SCHEMA query per target per refresh and makes the SQL
      -- work on both, so the ops layer can be updated without a lockstep image
      -- rebuild.
      probe_sql :=
        'SELECT COUNT(*) AS N FROM ' || tgt.STEM || '_PROD_DB.INFORMATION_SCHEMA.COLUMNS'
     || ' WHERE TABLE_SCHEMA = ''OPS'' AND TABLE_NAME = ''_DLT_RUNS'''
     || '   AND COLUMN_NAME = ''SERVICE_NAME''';
      EXECUTE IMMEDIATE :probe_sql;
      IF ((SELECT "N" FROM TABLE(RESULT_SCAN(LAST_QUERY_ID()))) > 0) THEN
        svc_col   := 'r.SERVICE_NAME';
        svc_group := ', r.SERVICE_NAME';
      ELSE
        svc_col   := 'NULL::VARCHAR';
        svc_group := '';
      END IF;

      merge_sql :=
        'MERGE INTO DLT_DB.OPS.PIPELINE_RUNS p USING ('
     || ' WITH dlt_runs AS ('
     || '   SELECT r._DLT_ID, r.PIPELINE, r.STATUS, r.LOAD_ID, r.FINISHED_AT, r.ERROR, r.RESOURCES,'
     || '          ' || svc_col || ' AS SERVICE_NAME,'
     || '          ANY_VALUE(r.ROW_COUNTS) AS ROW_COUNTS,'
     || '          SUM(CASE WHEN f.key = ''_dlt_pipeline_state'' THEN 0 ELSE f.value::number END) AS ROWS_LOADED'
     || '   FROM ' || tgt.STEM || '_PROD_DB.OPS._DLT_RUNS r,'
     || '        LATERAL FLATTEN(input => r.ROW_COUNTS, outer => TRUE) f'
     || '   GROUP BY r._DLT_ID, r.PIPELINE, r.STATUS, r.LOAD_ID, r.FINISHED_AT, r.ERROR, r.RESOURCES' || svc_group
     || ' ),'
     || ' dw AS (SELECT MIN(FINISHED_AT) AS DLT_RUNS_FROM FROM ' || tgt.STEM || '_PROD_DB.OPS._DLT_RUNS)'
     || ' SELECT ''' || tgt.STEM || ''' AS TARGET_DATABASE,'
     || '   t.PIPELINE, t.TASK_NAME, t.QUERY_ID, t.SERVICE_NAME, t.COMPUTE_POOL,'
     || '   t.RUN_STARTED_AT, t.RUN_ENDED_AT, t.DURATION_S, t.CONTAINER_SPAN_S, t.STARTUP_OVERHEAD_S,'
     || '   t.STATE AS TASK_STATE, d.STATUS AS DLT_STATUS,'
     || '   (t.STATE = ''SUCCEEDED'' AND d.STATUS IS DISTINCT FROM ''ok'') AS OUTCOME_DISAGREES,'
     || '   (d._DLT_ID IS NULL AND t.RUN_STARTED_AT >= dw.DLT_RUNS_FROM) AS DLT_RECORD_MISSING,'
     -- _DLT_RUNS.RESOURCES is a VARCHAR holding JSON (found live: a bare
     -- d.RESOURCES fails the INSERT arm with "expecting VARIANT but got
     -- VARCHAR"). ROW_COUNTS by contrast IS a VARIANT. The COALESCE keeps a
     -- hypothetical non-JSON string rather than dropping it to NULL.
     || '   d.ROWS_LOADED, d.ROW_COUNTS, d.LOAD_ID,'
     || '   COALESCE(TRY_PARSE_JSON(d.RESOURCES), TO_VARIANT(d.RESOURCES)) AS RESOURCES,'
     || '   COALESCE(d.ERROR, t.TASK_ERROR_MESSAGE) AS ERROR_TEXT, t.EXIT_STATUS,'
     || '   t.LOG_LINES, t.ERROR_LINES, t.WARNING_LINES, t.UNPARSED_LINES,'
     || '   t.METRIC_SAMPLES, t.CPU_CORES_MAX, t.CPU_SAMPLES, t.CPU_CORES_LIMIT,'
     || '   t.MEM_BYTES_MAX, t.MEM_SAMPLES, t.MEM_BYTES_REQUESTED, t.RESTARTS,'
     || '   t.TELEMETRY_AVAILABLE, t.CONTAINER_NEVER_STARTED'
     || ' FROM DLT_DB.OPS.TASK_RUNS t'
     || ' CROSS JOIN dw'
     -- PREFER SERVICE_NAME EQUALITY, FALL BACK TO THE TIME WINDOW.
     -- The time window is the weakest link in this whole layer: _DLT_RUNS carries
     -- no query id, so a run matches on pipeline name plus finished-inside-the-
     -- window, and two runs of the same pipeline finishing close together can
     -- only be told apart by time. observability.py now stamps
     -- SNOWFLAKE_SERVICE_NAME onto each row, which is an exact key for the same
     -- join.
     --
     -- Both arms are kept because SERVICE_NAME is NULL for anything that ran
     -- outside SPCS, and for rows written before it was stamped. The IS NULL
     -- guards make the two arms mutually exclusive, so a row can never match on
     -- both and produce a duplicate.
     || ' LEFT JOIN dlt_runs d'
     || '        ON d.PIPELINE = t.PIPELINE'
     || '       AND ( (d.SERVICE_NAME IS NOT NULL AND t.SERVICE_NAME IS NOT NULL'
     || '              AND d.SERVICE_NAME = t.SERVICE_NAME)'
     || '          OR ((d.SERVICE_NAME IS NULL OR t.SERVICE_NAME IS NULL)'
     || '              AND d.FINISHED_AT BETWEEN t.RUN_STARTED_AT AND t.RUN_ENDED_AT) )'
     -- MEMBERSHIP COMES FROM THE REGISTRY, NOT FROM THE PIPELINE NAME.
     -- The reference matched STARTSWITH(t.PIPELINE, '<stem>_'), which assumes a
     -- naming convention where the pipeline name embeds its target database.
     -- This template does not require that: `sample` and `pg_public` both target
     -- DLT and neither name mentions it. Reading membership from the registry is
     -- both correct here and one less convention for an adopter to obey.
     || ' WHERE t.PIPELINE IN (SELECT LOWER(NAME) FROM DLT_DB.OPS.PIPELINE_REGISTRY'
     || '                      WHERE ENABLED AND TARGET_DATABASE = ''' || tgt.STEM || ''')'
     || '   AND t.RUN_STARTED_AT >= DATEADD(''day'', -' || win_days || ', CURRENT_TIMESTAMP())'
     || ' QUALIFY ROW_NUMBER() OVER (PARTITION BY t.QUERY_ID ORDER BY d.FINISHED_AT DESC NULLS LAST) = 1'
     || ' ) s ON p.QUERY_ID = s.QUERY_ID'
     || ' WHEN MATCHED THEN UPDATE SET'
     || '   TARGET_DATABASE = s.TARGET_DATABASE, PIPELINE = s.PIPELINE, TASK_NAME = s.TASK_NAME,'
     || '   SERVICE_NAME = s.SERVICE_NAME, COMPUTE_POOL = s.COMPUTE_POOL,'
     || '   RUN_STARTED_AT = s.RUN_STARTED_AT, RUN_ENDED_AT = s.RUN_ENDED_AT,'
     || '   DURATION_S = s.DURATION_S, CONTAINER_SPAN_S = s.CONTAINER_SPAN_S,'
     || '   STARTUP_OVERHEAD_S = s.STARTUP_OVERHEAD_S, TASK_STATE = s.TASK_STATE,'
     || '   DLT_STATUS = s.DLT_STATUS, OUTCOME_DISAGREES = s.OUTCOME_DISAGREES,'
     || '   DLT_RECORD_MISSING = s.DLT_RECORD_MISSING, ROWS_LOADED = s.ROWS_LOADED,'
     || '   ROW_COUNTS = s.ROW_COUNTS, LOAD_ID = s.LOAD_ID, RESOURCES = s.RESOURCES,'
     || '   ERROR_TEXT = s.ERROR_TEXT, EXIT_STATUS = s.EXIT_STATUS,'
     || '   LOG_LINES = s.LOG_LINES, ERROR_LINES = s.ERROR_LINES,'
     || '   WARNING_LINES = s.WARNING_LINES, UNPARSED_LINES = s.UNPARSED_LINES,'
     || '   METRIC_SAMPLES = s.METRIC_SAMPLES, CPU_CORES_MAX = s.CPU_CORES_MAX,'
     || '   CPU_SAMPLES = s.CPU_SAMPLES, CPU_CORES_LIMIT = s.CPU_CORES_LIMIT,'
     || '   MEM_BYTES_MAX = s.MEM_BYTES_MAX, MEM_SAMPLES = s.MEM_SAMPLES,'
     || '   MEM_BYTES_REQUESTED = s.MEM_BYTES_REQUESTED, RESTARTS = s.RESTARTS,'
     || '   TELEMETRY_AVAILABLE = s.TELEMETRY_AVAILABLE,'
     || '   CONTAINER_NEVER_STARTED = s.CONTAINER_NEVER_STARTED,'
     || '   REFRESHED_AT = CURRENT_TIMESTAMP()'
     || ' WHEN NOT MATCHED THEN INSERT'
     || '   (TARGET_DATABASE, PIPELINE, TASK_NAME, QUERY_ID, SERVICE_NAME, COMPUTE_POOL,'
     || '    RUN_STARTED_AT, RUN_ENDED_AT, DURATION_S, CONTAINER_SPAN_S, STARTUP_OVERHEAD_S,'
     || '    TASK_STATE, DLT_STATUS, OUTCOME_DISAGREES, DLT_RECORD_MISSING, ROWS_LOADED,'
     || '    ROW_COUNTS, LOAD_ID, RESOURCES, ERROR_TEXT, EXIT_STATUS,'
     || '    LOG_LINES, ERROR_LINES, WARNING_LINES, UNPARSED_LINES,'
     || '    METRIC_SAMPLES, CPU_CORES_MAX, CPU_SAMPLES, CPU_CORES_LIMIT,'
     || '    MEM_BYTES_MAX, MEM_SAMPLES, MEM_BYTES_REQUESTED, RESTARTS,'
     || '    TELEMETRY_AVAILABLE, CONTAINER_NEVER_STARTED, REFRESHED_AT)'
     || ' VALUES'
     || '   (s.TARGET_DATABASE, s.PIPELINE, s.TASK_NAME, s.QUERY_ID, s.SERVICE_NAME, s.COMPUTE_POOL,'
     || '    s.RUN_STARTED_AT, s.RUN_ENDED_AT, s.DURATION_S, s.CONTAINER_SPAN_S, s.STARTUP_OVERHEAD_S,'
     || '    s.TASK_STATE, s.DLT_STATUS, s.OUTCOME_DISAGREES, s.DLT_RECORD_MISSING, s.ROWS_LOADED,'
     || '    s.ROW_COUNTS, s.LOAD_ID, s.RESOURCES, s.ERROR_TEXT, s.EXIT_STATUS,'
     || '    s.LOG_LINES, s.ERROR_LINES, s.WARNING_LINES, s.UNPARSED_LINES,'
     || '    s.METRIC_SAMPLES, s.CPU_CORES_MAX, s.CPU_SAMPLES, s.CPU_CORES_LIMIT,'
     || '    s.MEM_BYTES_MAX, s.MEM_SAMPLES, s.MEM_BYTES_REQUESTED, s.RESTARTS,'
     || '    s.TELEMETRY_AVAILABLE, s.CONTAINER_NEVER_STARTED, CURRENT_TIMESTAMP())';
      EXECUTE IMMEDIATE :merge_sql;
      targets_ok := targets_ok + 1;
    EXCEPTION
      WHEN OTHER THEN
        -- A target whose _DLT_RUNS does not exist yet must not fail the
        -- refresh for every other target. dlt creates that table on the first
        -- run and no DDL declares it, so a freshly registered target is
        -- legitimately missing until its first pipeline completes.
        --
        -- This handler also absorbs the first-load column problem: dlt does not
        -- create a column that received no data, so ERROR and RESOURCES are
        -- absent until something populates them. observability.py guarantees all
        -- declared columns exist on the first load; this handler is what keeps a
        -- violation of that guarantee from taking down the whole refresh.
        targets_err := targets_err + 1;
        err_note := ' last_target_error(' || tgt.STEM || '): ' || SQLERRM;
    END;
  END FOR;

  -- TASK_HISTORY.RETURN_VALUE comes ONLY from SYSTEM$SET_RETURN_VALUE (a proc's
  -- RETURN never reaches it), the function demands a constant (hence EXECUTE
  -- IMMEDIATE assembling a literal), and it errors outside a task (hence the
  -- guard). All three behaviours were verified live.
  BEGIN
    EXECUTE IMMEDIATE 'SELECT SYSTEM$SET_RETURN_VALUE(''logs +' || logs_n
      || ', metrics +' || metrics_n || ', runs ' || runs_n
      || ', targets ' || targets_ok || ' ok/' || targets_err || ' err'')';
  EXCEPTION
    WHEN OTHER THEN
      NULL;
  END;

  RETURN 'logs +' || logs_n || ', metrics +' || metrics_n
      || ', task_runs merged ' || runs_n
      || ', targets ' || targets_ok || ' ok / ' || targets_err || ' err'
      || IFF(use_hist, ' (account_usage backfill ran)', '')
      || err_note;
END;
$$;

-- ---------------------------------------------------------------------------
-- 4. The sweep helper. THE OBVIOUS DESIGN DOES NOT WORK AND WAS TRIED:
-- `EXECUTE TASK OBS_REFRESH` does NOT bypass a triggered task's WHEN clause.
-- With drained streams the manual fire lands in task history as SKIPPED
-- ("Conditional expression for task evaluated to false") -- which is exactly
-- the zero-event case the sweep exists for. Found live, 2026-08-09.
--
-- So the sweep calls SP_OBS_REFRESH directly, and the single-writer guarantee
-- is replaced by an in-flight check: skip if OBS_REFRESH is EXECUTING or has a
-- pending SCHEDULED fire (verified: no SCHEDULED row lingers at rest for a
-- triggered task with empty streams). The residual race -- stream data arriving
-- in the instant between check and call -- needs the sweep's 4-hour tick to
-- coincide with an event flush to the second; accepted.
-- ---------------------------------------------------------------------------
CREATE OR REPLACE PROCEDURE DLT_DB.OPS.SP_OBS_SWEEP()
RETURNS VARCHAR
LANGUAGE SQL
COMMENT = 'Timed backstop for runs that write no events (container never started; final verdict after the last flush): runs SP_OBS_REFRESH unless a triggered fire is already in flight.'
EXECUTE AS CALLER
AS
$$
DECLARE
  inflight INTEGER;
BEGIN
  inflight := (SELECT COUNT(*)
               FROM TABLE(DLT_DB.INFORMATION_SCHEMA.TASK_HISTORY(
                 TASK_NAME => 'OBS_REFRESH', RESULT_LIMIT => 10))
               WHERE STATE IN ('EXECUTING', 'SCHEDULED'));
  IF (inflight > 0) THEN
    RETURN 'skipped: OBS_REFRESH in flight';
  END IF;
  CALL DLT_DB.OPS.SP_OBS_REFRESH();
  RETURN 'swept';
END;
$$;

