-- =============================================================================
-- cdc/04_external_access.sql
-- Purpose : Allow the CDC SPCS service to reach the EXTERNAL source database. A
--           CDC source (MySQL/RDS, Postgres, ...) lives outside Snowflake, so the
--           service needs an External Access Integration for egress. Pass its name
--           to `make cdc-service-up EAI=<name>` (renders EXTERNAL_ACCESS_INTEGRATIONS).
-- Run as  : ACCOUNTADMIN (network rule + integration), then grant usage.
-- Prerequisites : cdc/02_service_user.sql (CDC_ROLE) if granting to it.
--
-- Replace the host:port with your source. MySQL defaults to 3306; Postgres 5432;
-- SQL Server 1433. Only the SPCS service (not local runs) needs this.
-- =============================================================================

USE ROLE ACCOUNTADMIN;

CREATE OR REPLACE NETWORK RULE DLT_DB.OPS.CDC_SOURCE_EGRESS
    MODE     = EGRESS
    TYPE     = HOST_PORT
    VALUE_LIST = ('your-db-host.rds.amazonaws.com:3306')
    COMMENT  = 'Egress to the CDC source database host:port.';

CREATE OR REPLACE EXTERNAL ACCESS INTEGRATION CDC_MYSQL_EAI
    ALLOWED_NETWORK_RULES = (DLT_DB.OPS.CDC_SOURCE_EGRESS)
    ENABLED = TRUE
    COMMENT = 'External access for the CDC Snowpipe Streaming service to reach the source DB.';

-- The role that creates the CDC service must be able to use the integration.
GRANT USAGE ON INTEGRATION CDC_MYSQL_EAI TO ROLE DLT_LOADER_ROLE;
