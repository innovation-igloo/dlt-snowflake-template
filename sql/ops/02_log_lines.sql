-- =============================================================================
-- ops/02_log_lines.sql
-- Purpose : Parsed SPCS job container log lines as a real table, one row per
--           line, fed incrementally by an append-only stream. V_LOG_LINES is a
--           thin passthrough so consumers can depend on a stable name.
-- Run as  : DLT_LOADER_ROLE, which owns it, matching every other prod object.
-- Prereq  : ops/01_event_table.sql (the event table, change tracking, and the
--           CREATE TABLE / CREATE STREAM grants).
-- Apply   : make setup-ops CONFIRM=1
--
-- WHY A TABLE AND NOT A VIEW
--   Parsing on read is what a view would do, and it costs 4.6 to 6.0 seconds per
--   uncached query against the run views, with compilation (2.5 to 3.6s)
--   exceeding execution. Snowflake re-expands and re-executes the whole regex
--   parse per query, and the result cache cannot help because the parse uses
--   CURRENT_TIMESTAMP() and metadata table functions, both of which disqualify
--   it.
--
--   A dynamic table is the other obvious answer and is worse here: it refreshes
--   on a clock whether or not data arrived, so it is up to TARGET_LAG stale at
--   exactly the moment someone opens an ops view to see whether a run finished.
--
--   So: the parse runs once per data arrival, driven by the stream below and the
--   triggered task in ops/06. Reads are plain table scans. Retention decouples
--   as a bonus, since parsed lines keep 90 days (ops/07) while the raw event
--   table keeps 30.
--
-- THE PARSE SQL LIVES IN ops/05, NOT HERE.
--   SP_OBS_REFRESH owns the INSERT that fills this table, so the regex and the
--   four wire formats it has to handle are documented there, next to the code
--   that implements them. One copy of the parse, one place to read about it.
--   This file owns the SHAPE: the table, the stream, and the view.
-- =============================================================================

USE ROLE DLT_LOADER_ROLE;

-- ---------------------------------------------------------------------------
-- 1. The table
--
-- EVENT_TS is TIMESTAMP_NTZ holding UTC, because the event table's TIMESTAMP is,
-- and ops/05 depends on that for its boundary comparisons against TASK_HISTORY,
-- which is TIMESTAMP_LTZ. See the CONVERT_TIMEZONE note there. Do not "fix" the
-- type here; the conversion belongs at the join, not in storage.
--
-- IF NOT EXISTS, never OR REPLACE. This table accumulates history that the raw
-- event table trims away after 30 days, so replacing it destroys the only copy.
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS DLT_DB.OPS.LOG_LINES (
    EVENT_TS        TIMESTAMP_NTZ,
    QUERY_ID        VARCHAR,
    SERVICE_NAME    VARCHAR,
    CONTAINER_NAME  VARCHAR,
    LOG_FORMAT      VARCHAR,
    SEVERITY        VARCHAR,
    LOGGER_NAME     VARCHAR,
    PIPELINE        VARCHAR,
    MESSAGE         VARCHAR,
    RAW_LINE        VARCHAR
)
COMMENT = 'One row per SPCS job container log line, parsed by SP_OBS_REFRESH (ops/05). Fed from STREAM_OBS_LOGS. Retention 90d (ops/07), decoupled from the 30d raw event table.';

-- ---------------------------------------------------------------------------
-- 2. The stream
--
-- ONE STREAM PER CONSUMER. Any DML that reads a stream advances the WHOLE offset
-- on commit, WHERE clause notwithstanding, so a second reader of this stream
-- would silently see nothing. ops/03 has its own stream on the same table for
-- exactly this reason, and that duplication is deliberate.
--
-- APPEND_ONLY is load-bearing twice over. SPCS only ever inserts, so nothing is
-- lost by it; and the weekly retention DELETE in ops/07 would otherwise land
-- tens of thousands of delete records here and re-fire the refresh task to
-- process nothing.
--
-- SHOW_INITIAL_ROWS makes the FIRST consumption return the whole table as of
-- stream creation plus everything since, exactly once, transactionally. The
-- bootstrap IS the first drain: no separate backfill, no quiet window, and no
-- seam between history and increment.
--
-- IF NOT EXISTS, never OR REPLACE. Replacing this stream re-arms
-- SHOW_INITIAL_ROWS, so the next drain re-emits the entire event table as
-- duplicates. Recreating it deliberately is how a full rebuild works, and only
-- SP_OBS_REFRESH(TRUE) does that, with the refresh task suspended.
-- ---------------------------------------------------------------------------
CREATE STREAM IF NOT EXISTS DLT_DB.OPS.STREAM_OBS_LOGS
    ON EVENT TABLE DLT_DB.OPS.DLT_EVENTS
    APPEND_ONLY = TRUE
    SHOW_INITIAL_ROWS = TRUE
    COMMENT = 'Feeds the log-line parse in SP_OBS_REFRESH (ops/05). One stream per consumer; ops/03 has its own. Never OR REPLACE casually: SHOW_INITIAL_ROWS re-arms and the next drain duplicates everything.';

-- ---------------------------------------------------------------------------
-- 3. The passthrough view
--
-- Consumers depend on V_LOG_LINES rather than the table, so the storage below it
-- can change without touching them. COPY GRANTS keeps existing SELECT grants
-- alive across a redefinition.
-- ---------------------------------------------------------------------------
CREATE OR REPLACE VIEW DLT_DB.OPS.V_LOG_LINES
    COPY GRANTS
    COMMENT = 'Passthrough over DLT_DB.OPS.LOG_LINES. Depend on this name, not the table.'
AS
SELECT * FROM DLT_DB.OPS.LOG_LINES;

GRANT SELECT ON TABLE DLT_DB.OPS.LOG_LINES   TO ROLE DLT_DEV_ROLE;
GRANT SELECT ON VIEW  DLT_DB.OPS.V_LOG_LINES TO ROLE DLT_DEV_ROLE;
