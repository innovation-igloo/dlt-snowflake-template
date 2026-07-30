-- =============================================================================
-- cdc/03_secrets.sql
-- Purpose : Snowflake SECRET objects that the CDC SPCS service mounts as env vars
--           (see deploy/spcs/cdc_service.tmpl.yaml). Keeps the private key and the
--           source DB password out of the image and out of git.
--             * CDC_KEY     -> mounted as CDC_PRIVATE_KEY  (snowflake.private_key_env)
--             * CDC_SRC_PW  -> mounted as SOURCE_PASSWORD   (source.password ${SOURCE_PASSWORD})
-- Run as  : SYSADMIN (owns DLT_DB.OPS). Grant USAGE to the service role.
-- Prerequisites : sql/base/* (DLT_DB.OPS), cdc/02_service_user.sql (CDC_ROLE).
--
-- NOTE: these are only needed for the in-Snowflake SPCS service. Local `make
-- cdc-run` reads the key from snowflake.private_key_path and the password from the
-- SOURCE_PASSWORD shell env, so you can skip this file for local development.
-- =============================================================================

USE ROLE SYSADMIN;

-- Private key: paste the FULL PEM body of the .p8 (including the
-- -----BEGIN/END PRIVATE KEY----- lines). streaming_writer passes it straight to
-- the Snowpipe Streaming client, so it must be the complete PEM.
CREATE SECRET IF NOT EXISTS DLT_DB.OPS.CDC_KEY
    TYPE          = GENERIC_STRING
    SECRET_STRING = '<paste the full RSA private-key PEM body here>'
    COMMENT       = 'RSA private key (PEM) for the CDC Snowpipe Streaming writer.';

-- Source database password (e.g. the MySQL/RDS cdc_reader password).
CREATE SECRET IF NOT EXISTS DLT_DB.OPS.CDC_SRC_PW
    TYPE          = GENERIC_STRING
    SECRET_STRING = '<paste the source DB password here>'
    COMMENT       = 'Source database password for the CDC capture adapter.';

-- The SPCS service reads these secrets; grant USAGE to the role that owns the
-- service (created via `make cdc-service-up`). Adjust the role as needed.
GRANT USAGE ON SECRET DLT_DB.OPS.CDC_KEY    TO ROLE DLT_LOADER_ROLE;
GRANT USAGE ON SECRET DLT_DB.OPS.CDC_SRC_PW TO ROLE DLT_LOADER_ROLE;
