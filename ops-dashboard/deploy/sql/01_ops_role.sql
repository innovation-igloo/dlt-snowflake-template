-- =============================================================================
-- ops-dashboard/deploy/sql/01_ops_role.sql
-- Purpose : OPS_DASHBOARD_ROLE, the role that OWNS the dashboard service.
-- Run as  : starts as USERADMIN, escalates per statement; apply by hand via
--           `make setup CONFIRM=1` from ops-dashboard/. Not in any CI filter,
--           deliberately, same as every other sql/ directory in this repo.
-- Prereq  : the observability layer (sql/ops/01 through 08) must be applied, since
--           every object granted below is created there.
--
-- WHY A DEDICATED ROLE, STATED BLUNTLY
--   Snowflake ingress authenticates WHO is knocking, but every request the
--   container makes runs as the SERVICE OWNER ROLE, not as the viewer. A service
--   owned by DLT_LOADER_ROLE would hand anyone with endpoint access a role that
--   owns production Tasks and can write to the RAW schemas. So the dashboard's
--   owner role holds SELECT and nothing else: the blast radius of the endpoint is
--   read-only observability data.
--
--   Corollary: 03_service.sql must be run AS OPS_DASHBOARD_ROLE. Creating the
--   service as SYSADMIN by accident makes SYSADMIN the owner, and undoing that
--   requires per-object GRANT OWNERSHIP surgery.
--
-- ADDING A PIPELINE OR A WHOLE NEW TARGET DATABASE NEEDS NOTHING HERE
--   Every run lands in DLT_DB.OPS.PIPELINE_RUNS with a TARGET_DATABASE column,
--   maintained by SP_OBS_REFRESH, which discovers target databases from the
--   registry at run time. There are deliberately no per-target grants below: one
--   table serves the whole fleet, so this file does not grow as the fleet does.
-- =============================================================================

USE ROLE USERADMIN;
CREATE ROLE IF NOT EXISTS OPS_DASHBOARD_ROLE
    COMMENT = 'Owns the ops-dashboard SPCS service. SELECT-only on observability objects.';
GRANT ROLE OPS_DASHBOARD_ROLE TO ROLE SYSADMIN;

USE ROLE SYSADMIN;

-- Control plane: the views, the run tables, the registry, the spec stage, the
-- image repo.
GRANT USAGE ON DATABASE DLT_DB TO ROLE OPS_DASHBOARD_ROLE;
GRANT USAGE ON SCHEMA DLT_DB.OPS TO ROLE OPS_DASHBOARD_ROLE;
GRANT USAGE ON SCHEMA DLT_DB.DEPLOY TO ROLE OPS_DASHBOARD_ROLE;

GRANT SELECT ON VIEW DLT_DB.OPS.V_TASK_RUNS TO ROLE OPS_DASHBOARD_ROLE;
GRANT SELECT ON VIEW DLT_DB.OPS.V_LOG_LINES TO ROLE OPS_DASHBOARD_ROLE;
GRANT SELECT ON VIEW DLT_DB.OPS.V_METRICS   TO ROLE OPS_DASHBOARD_ROLE;

-- The run spine: one table for the whole fleet, TARGET_DATABASE holding the
-- uppercase registry stem. Granted on the table rather than a view because there
-- is deliberately no V_PIPELINE_RUNS; see sql/ops/04_run_tables.sql.
GRANT SELECT ON TABLE DLT_DB.OPS.PIPELINE_RUNS TO ROLE OPS_DASHBOARD_ROLE;

GRANT SELECT ON TABLE DLT_DB.OPS.PIPELINE_REGISTRY TO ROLE OPS_DASHBOARD_ROLE;
GRANT READ ON STAGE DLT_DB.DEPLOY.SPECS TO ROLE OPS_DASHBOARD_ROLE;
GRANT READ ON IMAGE REPOSITORY DLT_DB.DEPLOY.IMAGES TO ROLE OPS_DASHBOARD_ROLE;

-- The service object itself lives in DLT_DB.DEPLOY beside the job services.
GRANT CREATE SERVICE ON SCHEMA DLT_DB.DEPLOY TO ROLE OPS_DASHBOARD_ROLE;

-- Queries the service runs use the ops warehouse: XSMALL with a 60s auto-suspend,
-- created by sql/ops/01_event_table.sql.
GRANT USAGE ON WAREHOUSE DLT_OPS_WH TO ROLE OPS_DASHBOARD_ROLE;

-- A public endpoint requires this account-level privilege on the CREATING role.
-- ACCOUNTADMIN is unavoidable here and this is the only statement that needs it.
USE ROLE ACCOUNTADMIN;
GRANT BIND SERVICE ENDPOINT ON ACCOUNT TO ROLE OPS_DASHBOARD_ROLE;
