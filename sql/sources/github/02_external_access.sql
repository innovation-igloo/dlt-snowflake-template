-- =============================================================================
-- sql/sources/github/02_external_access.sql
-- Purpose : Let SPCS jobs reach api.github.com for the shipped `github_issues`
--           example. A container has NO network egress by default, so every
--           rest_api pipeline needs this, in dev AND in prod.
-- Run as  : ACCOUNTADMIN (network rule + integration), then grant usage.
-- Apply   : make setup-source SOURCE=github CONFIRM=1
--
-- WHY THIS IS THE ONLY SOURCE COMMITTED TO THE TEMPLATE
--   `github_issues` is the shipped scheduled example, and a scheduled pipeline must
--   declare its secret, env var and external access integration or validation rejects it
--   (a Task passes no arguments, so a schedule with no bindings can never run). So the
--   example needs real DDL, or it would have to drop its schedule and stop demonstrating
--   the production path at all.
--
--   Everything else under sql/sources/ is generated: `make new-source NAME=... HOST=...`.
--
-- NOTE THERE IS NO 01_databases.sql HERE, deliberately. This example loads into the
-- SHARED DLT_DEV_DB / DLT_PROD_DB (its registry entry leaves `database` at the default
-- stem `DLT`), so sql/dev/01_dev_db.sql and sql/prod/01_prod_db.sql already cover it.
-- A source that wants its own databases gets a generated 01_databases.sql.
--
-- THIS LIVES IN sources/<name>/ RATHER THAN base/ BECAUSE IT IS THE OPPOSITE OF SHARED.
-- Put it in base/ and `make setup-base` hands every adopter of this template an
-- integration pointed at GitHub whether they want one or not.
--
-- The OBJECTS are still account-level and shared between environments: one EAI serves
-- both DLT_DEV_ROLE and DLT_LOADER_ROLE. It is the DEFINITION that belongs to a source.
--
-- THE PORT IS REQUIRED in VALUE_LIST; a bare hostname is not enough. List every host the
-- source touches, including any auth or CDN host it redirects to. A missing host shows up
-- as a connection timeout, which reads like the API being down.
-- =============================================================================

USE ROLE ACCOUNTADMIN;

CREATE OR REPLACE NETWORK RULE DLT_DB.OPS.GITHUB_API_EGRESS
    MODE       = EGRESS
    TYPE       = HOST_PORT
    VALUE_LIST = ('api.github.com:443')
    COMMENT    = 'HTTPS egress for the github_issues rest_api example.';

CREATE OR REPLACE EXTERNAL ACCESS INTEGRATION GITHUB_API_EAI
    ALLOWED_NETWORK_RULES = (DLT_DB.OPS.GITHUB_API_EGRESS)
    ENABLED = TRUE
    COMMENT = 'External access for dlt SPCS jobs loading the GitHub API.';

-- Both roles create SPCS jobs: DLT_DEV_ROLE for ad-hoc dev runs, DLT_LOADER_ROLE via the
-- scheduled Tasks. The registry entry names this integration in its `external_access`
-- field, and generate_tasks.py emits it into the Task DDL before the FROM clause.
GRANT USAGE ON INTEGRATION GITHUB_API_EAI TO ROLE DLT_DEV_ROLE;
GRANT USAGE ON INTEGRATION GITHUB_API_EAI TO ROLE DLT_LOADER_ROLE;
