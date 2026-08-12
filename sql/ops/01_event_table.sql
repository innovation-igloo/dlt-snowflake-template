-- =============================================================================
-- ops/01_event_table.sql
-- Purpose : A dedicated event table for SPCS job telemetry, plus the small
--           warehouse the observability layer refreshes on.
-- Run as  : SYSADMIN, with one ACCOUNTADMIN block at the end. Binding the
--           account event table is not a privilege SYSADMIN holds.
-- Prereq  : base/02_control_plane.sql (DLT_DB and DLT_DB.OPS must exist, and it
--           grants CREATE TASK on OPS plus EXECUTE TASK on the account).
-- Apply   : make setup-ops CONFIRM=1
--
-- ###########################################################################
-- ## READ THIS BEFORE APPLYING. THIS FILE REDIRECTS ACCOUNT-WIDE TELEMETRY. ##
-- ###########################################################################
--
-- WHY A DEDICATED EVENT TABLE AND NOT THE SHARED SNOWFLAKE.TELEMETRY.EVENTS
--   The shared table already receives this telemetry and needs no setup, so the
--   burden is on this file to justify a second one. Three reasons:
--
--     1. Retention. Event tables are never auto-purged, and ops/07 DELETEs from
--        this one on a schedule. DELETE on the shared table is permitted, but it
--        is an account-level object: trimming it on our cadence imposes this
--        project's retention policy on anything else that ever logs there.
--
--     2. Ownership and grants. DLT_LOADER_ROLE owns this table and is granted
--        exactly SELECT and DELETE. Access to the shared table cannot be scoped
--        to one project's roles.
--
--     3. The ops layer literally cannot read the shared table. This is the
--        decisive one and it is not about change tracking. Streams on
--        SNOWFLAKE.TELEMETRY.EVENTS work: measured 2026-08-11, an APPEND_ONLY
--        stream on it was created and returned 4,557,131 rows. But that was as
--        ACCOUNTADMIN. With secondary roles disabled, DLT_LOADER_ROLE cannot see
--        SNOWFLAKE.TELEMETRY at all, EVEN WITH `IMPORTED PRIVILEGES ON DATABASE
--        SNOWFLAKE` granted, because that privilege reaches ACCOUNT_USAGE and
--        not TELEMETRY. A task runs the owner's primary role alone, and this
--        layer is loader-owned and task-driven, so the shared table is
--        unreachable in exactly the execution context that matters.
--
--        Note how that was nearly measured wrong. An interactive session carries
--        secondary roles, so the first probe as DLT_LOADER_ROLE appeared to
--        succeed and resolved the shared table through a secondary role. Any
--        privilege test that is meant to predict task behaviour must run
--        `USE SECONDARY ROLES NONE` first, or it proves nothing.
--
-- THE BINDING MUST BE AT ACCOUNT LEVEL. A DATABASE-LEVEL BINDING DOES NOTHING.
--   The general event-table documentation says a database-level EVENT_TABLE
--   overrides the account-level one for objects in that database. That holds for
--   UDFs and stored procedures. It does NOT hold for Snowpark Container
--   Services. Every SPCS telemetry path is documented against the account
--   parameter: container logs, platform metrics, platform events, and
--   application metrics and traces all say "the event table configured for your
--   account", and each directs you to `SHOW PARAMETERS ... IN ACCOUNT`.
--
--   The confirming detail is an asymmetry in the same documentation. For
--   LOG_EVENT_LEVEL it states explicitly that a service "can inherit the value
--   of the parameter that is set on the schema, database, or the account". For
--   EVENT_TABLE it says no such thing. Snowflake documents inheritance where it
--   exists, so the omission is deliberate.
--
--   This file therefore sets ONLY the account binding. A database-level binding
--   is deliberately not set: it would be free and harmless, but a file that
--   argues at length that database-level does nothing and then sets one anyway
--   teaches the opposite of its own finding to anyone who skims it.
--
-- TAKING THE ACCOUNT BINDING IS DESTRUCTIVE IF ANYTHING ELSE USES IT.
--   There is one account event table. Pointing it here moves telemetry for
--   EVERYTHING in the account, and whatever was reading the previous table goes
--   blind from this moment on. This is not a theoretical caveat: the account
--   this template was verified on had the parameter pointed at an unrelated
--   Openflow demo's table, and applying this file stopped that demo's
--   telemetry.
--
--   CHECK BEFORE YOU APPLY, and do not skip this because the account looks
--   quiet:
--
--     SHOW PARAMETERS LIKE 'EVENT_TABLE' IN ACCOUNT;
--     -- If level is blank, the default is in force and nothing else has claimed
--     -- it. If level = ACCOUNT, something set it deliberately. Find out what
--     -- reads it before continuing.
--
--     -- Then, against whatever that parameter names:
--     SELECT RESOURCE_ATTRIBUTES:"snow.service.type"::string AS SERVICE_TYPE,
--            RESOURCE_ATTRIBUTES:"snow.database.name"::string AS DB,
--            COUNT(*) AS ROWS_14D
--       FROM <the currently bound event table>
--      WHERE TIMESTAMP > DATEADD(day, -14, CURRENT_TIMESTAMP())
--      GROUP BY 1, 2 ORDER BY 3 DESC;
--     -- Anything that is not this project's own SPCS jobs is telemetry you are
--     -- about to redirect.
--
--   To reverse: ALTER ACCOUNT SET EVENT_TABLE = <the previous table>; then cycle
--   any pool with live nodes, per the next section.
--
--   If you cannot take the binding, this design does not fit. The observability
--   layer needs an event table it owns, for reason 3 above. Reading telemetry
--   without the binding is possible through the per-service helper functions
--   (<service>!SPCS_GET_LOGS, !SPCS_GET_METRICS, !SPCS_GET_EVENTS, which need
--   only MONITOR on the service), but no stream can sit on a table function, so
--   that path is polled views rather than this materialised one.
--
-- SETTING THE PARAMETER IS NOT ENOUGH. A LIVE COMPUTE POOL NODE KEEPS THE OLD ONE.
--   An SPCS node resolves its event table when the NODE starts, not per job, so
--   a pool with a warm node goes on writing to the previous table indefinitely.
--   Recreating the SERVICE is not the same thing and does not help.
--
--   So after applying this file, suspend any pool that has live nodes:
--
--     ALTER COMPUTE POOL DLT_DEV_POOL SUSPEND;
--     ALTER COMPUTE POOL DLT_POOL     SUSPEND;
--
--   A pool already suspended with zero nodes needs nothing: its next job
--   provisions a node that reads the new binding.
--
-- CUTOVER CONSEQUENCE
--   Rows already collected stay where they are. History splits at the moment of
--   binding, and one straddling run can appear in both tables, with its logs in
--   the old one and its late-flushed metrics in the new one. Expect exactly one
--   such run and do not read it as a partial failure.
--
--   This is why this file runs BEFORE metrics are enabled in the job spec
--   (Gate 4 of WORKFLOW-1.md): every metric ever emitted then lands here and the
--   metric series has no seam. The log series has one, and that is accepted.
-- =============================================================================

USE ROLE SYSADMIN;

-- ---------------------------------------------------------------------------
-- 1. Observability warehouse
--
-- Deliberately not DLT_WH. That warehouse is sized for the MERGE and COPY on the
-- load path; charging refreshes to it would make load cost and observability
-- cost inseparable in METERING_HISTORY, and being able to answer what things
-- cost is the point of this layer.
--
-- XSMALL with a 60 second auto-suspend. The refresh workload is short bursts on
-- data arrival plus a few crons, not a stream.
-- ---------------------------------------------------------------------------
CREATE WAREHOUSE IF NOT EXISTS DLT_OPS_WH
    WAREHOUSE_SIZE      = XSMALL
    WAREHOUSE_TYPE      = STANDARD
    AUTO_SUSPEND        = 60
    AUTO_RESUME         = TRUE
    INITIALLY_SUSPENDED = TRUE
    COMMENT             = 'Refresh and retention for the dlt observability layer. Separate from DLT_WH so ingestion and observability cost can be told apart.';

GRANT USAGE   ON WAREHOUSE DLT_OPS_WH TO ROLE DLT_LOADER_ROLE;
GRANT OPERATE ON WAREHOUSE DLT_OPS_WH TO ROLE DLT_LOADER_ROLE;

-- ---------------------------------------------------------------------------
-- 2. The event table
--
-- DATA_RETENTION_TIME_IN_DAYS = 1 PURGES NOTHING. It is Time Travel only.
-- Event tables are never auto-purged by Snowflake; row retention is a scheduled
-- DELETE and lives in ops/07_retention.sql. One day is the default and is enough
-- to undo a mistaken DELETE.
--
-- CHANGE_TRACKING is load-bearing: ops/02 and ops/03 hang APPEND_ONLY streams
-- off this table, and a stream requires change tracking on its source.
--
-- IF NOT EXISTS, never OR REPLACE. Replacing this table discards telemetry that
-- has not been parsed into LOG_LINES and METRIC_SAMPLES yet, and re-creating it
-- also resets the streams that feed them.
-- ---------------------------------------------------------------------------
CREATE EVENT TABLE IF NOT EXISTS DLT_DB.OPS.DLT_EVENTS
    DATA_RETENTION_TIME_IN_DAYS = 1
    COMMENT = 'SPCS container logs and platform metrics for dlt job services. Bound as the account event table by this file. Retention: ops/07.';

-- Asserted rather than assumed. Event tables are created with change tracking
-- already enabled, but the ops/02 and ops/03 streams hard-depend on it, so a
-- silent default is not good enough to build on.
ALTER TABLE DLT_DB.OPS.DLT_EVENTS SET CHANGE_TRACKING = TRUE;

-- ---------------------------------------------------------------------------
-- 3. Grants
--
-- SELECT so the loader role can read telemetry, DELETE so the retention task in
-- ops/07 can trim it.
--
-- NO INSERT, deliberately. Rows arrive from the platform, not from any role, and
-- granting INSERT would suggest otherwise to the next reader.
-- ---------------------------------------------------------------------------
GRANT SELECT ON TABLE DLT_DB.OPS.DLT_EVENTS TO ROLE DLT_LOADER_ROLE;
GRANT DELETE ON TABLE DLT_DB.OPS.DLT_EVENTS TO ROLE DLT_LOADER_ROLE;
GRANT SELECT ON TABLE DLT_DB.OPS.DLT_EVENTS TO ROLE DLT_DEV_ROLE;

-- The objects in ops/02 through ops/07 are created and owned by DLT_LOADER_ROLE,
-- matching every other production object, so the privileges belong on the
-- schema. A missing one fails at apply time with "Insufficient privileges to
-- operate on schema 'OPS'", which names the schema rather than the missing
-- privilege and reads like a role problem. It is not.
--
-- CREATE TASK on this schema and EXECUTE TASK on the account come from
-- base/02_control_plane.sql.
GRANT CREATE TABLE, CREATE STREAM, CREATE VIEW, CREATE PROCEDURE
   ON SCHEMA DLT_DB.OPS TO ROLE DLT_LOADER_ROLE;

-- ---------------------------------------------------------------------------
-- 4. Bind the event table (ACCOUNTADMIN)
--
-- This is the statement the header is about. Without it the table above stays
-- empty forever while every parameter reads back exactly as intended, because
-- SPCS consults the account parameter and nothing else.
-- ---------------------------------------------------------------------------
USE ROLE ACCOUNTADMIN;
ALTER ACCOUNT SET EVENT_TABLE = DLT_DB.OPS.DLT_EVENTS;

-- SP_OBS_REFRESH (ops/05) reads ACCOUNT_USAGE.TASK_HISTORY for runs that have
-- aged out of the INFORMATION_SCHEMA window, and INTERACTIVE TESTING CANNOT
-- PROVE THIS GRANT IS PRESENT. A user session carries secondary roles, so
-- `USE ROLE DLT_LOADER_ROLE` followed by an ACCOUNT_USAGE query can succeed
-- through a secondary role while the loader role itself holds nothing. A task
-- session runs the owner's primary role alone and fails with
-- "Schema 'SNOWFLAKE.ACCOUNT_USAGE' does not exist or not authorized".
--
-- To verify honestly: USE SECONDARY ROLES NONE, then query.
--
-- IMPORTED PRIVILEGES is the only grantable privilege on a shared database. Note
-- that it confers read on ACCOUNT_USAGE but NOT on SNOWFLAKE.TELEMETRY, which is
-- reason 3 in the header.
GRANT IMPORTED PRIVILEGES ON DATABASE SNOWFLAKE TO ROLE DLT_LOADER_ROLE;

USE ROLE SYSADMIN;

-- ---------------------------------------------------------------------------
-- Verify, in this order. The second query is the half people skip, and skipping
-- it proves nothing, because both tables could be receiving.
--
--   SHOW PARAMETERS LIKE 'EVENT_TABLE' IN ACCOUNT;
--     -> value = DLT_DB.OPS.DLT_EVENTS, level = ACCOUNT
--     A blank level means the default is still in force and SPCS will keep
--     writing elsewhere. Check ACCOUNT, not DATABASE.
--
--   -- suspend any pool with live nodes, then run one dev job:
--   --   make run-spcs NAME=sample
--
--   SELECT COUNT(*) FROM DLT_DB.OPS.DLT_EVENTS
--    WHERE RESOURCE_ATTRIBUTES:"snow.service.type"::string = 'Job';  -- expect > 0
--
--   SELECT MAX(TIMESTAMP) FROM <the previously bound event table>
--    WHERE RESOURCE_ATTRIBUTES:"snow.service.type"::string = 'Job';  -- expect UNCHANGED
-- ---------------------------------------------------------------------------
