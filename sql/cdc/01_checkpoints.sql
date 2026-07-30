-- =============================================================================
-- cdc/01_checkpoints.sql
-- Purpose : Durable CDC capture-position store. A CDC service running in SPCS has
--           an ephemeral filesystem, so it persists its source position (binlog
--           file+pos, LSN, ...) here instead of a local JSON file. Keyed by the
--           CDC pipeline name from pipelines/cdc/config/registry.yml.
--           Read/written by pipelines/cdc/checkpoint_store.SnowflakeCheckpointStore.
-- Run as  : SYSADMIN (owns DLT_DB / the OPS schema; grants to the loader role).
-- Prerequisites : sql/base/* (DLT_DB, OPS schema, DLT_LOADER_ROLE must exist).
-- =============================================================================

USE ROLE SYSADMIN;

CREATE TABLE IF NOT EXISTS DLT_DB.OPS.CDC_CHECKPOINTS (
    pipeline    STRING            NOT NULL,
    position    VARIANT,
    updated_at  TIMESTAMP_NTZ     DEFAULT CURRENT_TIMESTAMP(),
    CONSTRAINT pk_cdc_checkpoints PRIMARY KEY (pipeline)
)
COMMENT = 'Durable CDC capture positions (Snowpipe Streaming), keyed by pipeline name.';

-- The CDC service reads/writes its checkpoint over the ambient SPCS OAuth token,
-- as the role it runs under. Grant that role DML here (adjust if you run the
-- service as a different role).
GRANT SELECT, INSERT, UPDATE ON TABLE DLT_DB.OPS.CDC_CHECKPOINTS TO ROLE DLT_LOADER_ROLE;
