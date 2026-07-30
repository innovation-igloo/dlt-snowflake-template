-- =============================================================================
-- cdc/02_service_user.sql
-- Purpose : Create the CDC service account + role for Snowpipe Streaming.
--           Snowpipe Streaming REQUIRES key-pair auth on the writer, and the pipe
--           must be created by a role that owns (or has CREATE PIPE on) the target
--           schema. A TYPE=SERVICE user also side-steps MFA/SSO auth policies that
--           block key-pair for person users.
-- Run as  : USERADMIN for the user/role; SYSADMIN for the CREATE PIPE grant.
-- Prerequisites : sql/base/01_roles.sql. Fill in the placeholders below.
--
-- These names match the example in pipelines/cdc/config/registry.yml (user CDC_LOADER,
-- role CDC_ROLE). Change them there too if you rename.
-- =============================================================================

USE ROLE USERADMIN;

-- ---------------------------------------------------------------------------
-- 1. Role + service user
-- ---------------------------------------------------------------------------
CREATE ROLE IF NOT EXISTS CDC_ROLE
    COMMENT = 'Owns CDC target objects (landing table, pipe, Dynamic Table) and runs the streaming writer.';

CREATE USER IF NOT EXISTS CDC_LOADER
    TYPE              = SERVICE
    DEFAULT_ROLE      = CDC_ROLE
    DEFAULT_WAREHOUSE = DLT_WH
    COMMENT           = 'Service account for CDC + Snowpipe Streaming.';

GRANT ROLE CDC_ROLE TO USER CDC_LOADER;
-- Let SYSADMIN manage CDC_ROLE-owned objects if desired.
GRANT ROLE CDC_ROLE TO ROLE SYSADMIN;

-- ---------------------------------------------------------------------------
-- 2. Key-pair auth (REQUIRED by Snowpipe Streaming)
-- ---------------------------------------------------------------------------
-- Generate a 2048-bit RSA key pair locally:
--   openssl genrsa 2048 | openssl pkcs8 -topk8 -nocrypt -out cdc_loader_rsa.p8
--   openssl rsa -in cdc_loader_rsa.p8 -pubout -out cdc_loader_rsa.pub
-- Strip the PEM header/footer from the .pub and paste the base64 body below.
-- The .p8 private key body goes into the SECRET in cdc/03_secrets.sql (SPCS) and
-- is referenced locally via snowflake.private_key_path in cdc/config/registry.yml.
--
-- ALTER USER CDC_LOADER SET RSA_PUBLIC_KEY = '<paste base64 public key body here>';

-- ---------------------------------------------------------------------------
-- 3. Privileges on the CDC TARGET schema (where landing/pipe/current live)
-- ---------------------------------------------------------------------------
-- Replace <TARGET_DB>.<TARGET_SCHEMA> with the schema that holds the CDC objects.
-- CREATE PIPE on the schema is what lets the streaming pipe be created; USAGE +
-- table privileges let the writer land rows and the Dynamic Table refresh.
USE ROLE SYSADMIN;
-- GRANT USAGE ON DATABASE  <TARGET_DB>                    TO ROLE CDC_ROLE;
-- GRANT USAGE ON SCHEMA    <TARGET_DB>.<TARGET_SCHEMA>    TO ROLE CDC_ROLE;
-- GRANT CREATE PIPE, CREATE TABLE, CREATE DYNAMIC TABLE
--   ON SCHEMA <TARGET_DB>.<TARGET_SCHEMA>                 TO ROLE CDC_ROLE;
-- GRANT USAGE ON WAREHOUSE DLT_WH                         TO ROLE CDC_ROLE;
-- Also grant CDC_ROLE the checkpoint DML if the service runs as CDC_ROLE:
-- GRANT SELECT, INSERT, UPDATE ON TABLE DLT_DB.OPS.CDC_CHECKPOINTS TO ROLE CDC_ROLE;
-- GRANT SELECT ON TABLE DLT_DB.OPS.PIPELINE_REGISTRY     TO ROLE CDC_ROLE;
