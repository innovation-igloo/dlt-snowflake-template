-- =============================================================================
-- ops/03_metrics.sql
-- Purpose : SPCS platform metric samples as a real table, one row per sample,
--           fed incrementally by an append-only stream. V_METRICS is a thin
--           passthrough so consumers can depend on a stable name.
-- Run as  : DLT_LOADER_ROLE, which owns it.
-- Prereq  : ops/01_event_table.sql.
-- Apply   : make setup-ops CONFIRM=1
--
-- Same materialisation reasoning as ops/02, and the same rule about where the
-- work lives: the JSON extraction and the METRIC_GROUP mapping are in
-- SP_OBS_REFRESH (ops/05), next to the INSERT that runs them. This file owns the
-- shape.
--
-- WHY METRICS ARE A SEPARATE TABLE FROM LOGS
--   They share an event table and nothing else. A log row has a message, a
--   severity and a logger; a metric row has a name and a number and no message
--   at all. One table for both gives every row half a table of NULLs.
--
-- READ THIS DENSITY WARNING BEFORE BUILDING ANYTHING ON THESE NUMBERS
--   The scrape interval is roughly 30 seconds and a pipeline run lasts on the
--   order of 1 to 2 minutes, so a run yields only a handful of samples of each
--   varying metric. MAX() over a run is therefore A SAMPLED READING, NOT A PEAK.
--   A memory spike sharp enough to kill a container will usually fall between
--   scrapes and never appear at all.
--
--   These are useful as a trend across many runs and misleading as a per-run
--   maximum. That is why ops/04 carries a sample count beside every aggregate:
--   an aggregate over 2 samples and one over 40 should not look alike.
--
-- WHAT IS ACTUALLY EMITTED, WHICH IS NARROWER THAN THE DOCUMENTED LIST
--   Request metric groups in the service spec (Gate 4 of WORKFLOW-1.md wires
--   `platformMonitor.metricConfig.groups` into the templates). Two things worth
--   knowing before you build on the output:
--
--     The `storage` group emits nothing for these jobs. Storage metrics are
--     collected from block-storage volumes, and these containers mount none. Do
--     not request it and then wonder why the table has no volume rows.
--
--     There is effectively no container exit code, though the documentation
--     lists one. `container.state.last.finished.exitcode` is documented as being
--     emitted "if a container has restarted previously", and a job container
--     that starts once and exits has no previous run, so the metric never
--     appears. Failure reason therefore comes from TASK_HISTORY.ERROR_MESSAGE in
--     ops/05, not from a metric. If you see this metric in your own account,
--     something restarted, which is itself worth knowing.
-- =============================================================================

USE ROLE DLT_LOADER_ROLE;

-- ---------------------------------------------------------------------------
-- 1. The table
--
-- EVENT_TS is TIMESTAMP_NTZ holding UTC, matching the event table and ops/02.
-- See the CONVERT_TIMEZONE note in ops/05 before changing it.
--
-- IF NOT EXISTS, never OR REPLACE: this table outlives the raw rows it was
-- parsed from, because the event table trims at 30 days and this keeps 90.
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS DLT_DB.OPS.METRIC_SAMPLES (
    EVENT_TS             TIMESTAMP_NTZ,
    QUERY_ID             VARCHAR,
    SERVICE_NAME         VARCHAR,
    COMPUTE_POOL         VARCHAR,
    NODE_INSTANCE_FAMILY VARCHAR,
    NODE_ID              VARCHAR,
    METRIC_NAME          VARCHAR,
    METRIC_VALUE         FLOAT,
    METRIC_UNIT          VARCHAR,
    METRIC_TYPE          VARCHAR,
    METRIC_DESCRIPTION   VARCHAR,
    METRIC_GROUP         VARCHAR
)
COMMENT = 'One row per SPCS platform metric sample, decoded by SP_OBS_REFRESH (ops/05). Fed from STREAM_OBS_METRICS. Retention 90d (ops/07). Samples are ~30s apart: aggregates are sampled readings, not peaks.';

-- ---------------------------------------------------------------------------
-- 2. The stream
--
-- Its own stream, separate from ops/02's, because reading a stream advances the
-- whole offset on commit and two consumers cannot share one. APPEND_ONLY so the
-- weekly retention DELETE in ops/07 is invisible here. SHOW_INITIAL_ROWS so the
-- first drain is also the backfill.
--
-- IF NOT EXISTS, never OR REPLACE: replacing re-arms SHOW_INITIAL_ROWS and the
-- next drain duplicates everything.
-- ---------------------------------------------------------------------------
CREATE STREAM IF NOT EXISTS DLT_DB.OPS.STREAM_OBS_METRICS
    ON EVENT TABLE DLT_DB.OPS.DLT_EVENTS
    APPEND_ONLY = TRUE
    SHOW_INITIAL_ROWS = TRUE
    COMMENT = 'Feeds the metric decode in SP_OBS_REFRESH (ops/05). One stream per consumer; ops/02 has its own. Never OR REPLACE casually: SHOW_INITIAL_ROWS re-arms.';

-- ---------------------------------------------------------------------------
-- 3. The passthrough view
-- ---------------------------------------------------------------------------
CREATE OR REPLACE VIEW DLT_DB.OPS.V_METRICS
    COPY GRANTS
    COMMENT = 'Passthrough over DLT_DB.OPS.METRIC_SAMPLES. Depend on this name, not the table.'
AS
SELECT * FROM DLT_DB.OPS.METRIC_SAMPLES;

GRANT SELECT ON TABLE DLT_DB.OPS.METRIC_SAMPLES TO ROLE DLT_DEV_ROLE;
GRANT SELECT ON VIEW  DLT_DB.OPS.V_METRICS       TO ROLE DLT_DEV_ROLE;
