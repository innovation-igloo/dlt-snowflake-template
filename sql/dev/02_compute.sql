-- =============================================================================
-- dev/02_compute.sql
-- Purpose : Create the DEVELOPMENT compute -- a small SPCS compute pool and a
--           single-cluster warehouse -- so dev runs are isolated from prod for
--           cost attribution and blast radius. Granted to DLT_DEV_ROLE.
-- Run as  : SYSADMIN. Creating a compute pool needs the account-level CREATE
--           COMPUTE POOL privilege; grant it to SYSADMIN once (see the commented
--           ACCOUNTADMIN line below) if your SYSADMIN does not already have it.
-- Prerequisites : base/01_roles.sql.
-- Cost note: kept intentionally small (single node / single cluster). Dev jobs
--            are ad-hoc, so AUTO_SUSPEND is short.
-- Gen2 note : GENERATION = '2' is set explicitly here for the same reason as in
--             prod/02_compute.sql, where the region caveats, the QAS default and the
--             upgrade path for an existing warehouse are documented in full. Dev and
--             prod should not differ in generation, or a load that is fast in dev is
--             slow in prod and nothing in either file says why.
--             The quotes are required: `GENERATION = 2` fails with
--             "invalid value [2] for parameter 'GENERATION'".
-- =============================================================================

-- One-time, only if SYSADMIN lacks the privilege (uncomment and run as ACCOUNTADMIN):
--   USE ROLE ACCOUNTADMIN;
--   GRANT CREATE COMPUTE POOL ON ACCOUNT TO ROLE SYSADMIN;

USE ROLE SYSADMIN;

-- ---------------------------------------------------------------------------
-- 1. Dev SPCS compute pool
-- ---------------------------------------------------------------------------
CREATE COMPUTE POOL IF NOT EXISTS DLT_DEV_POOL
    MIN_NODES          = 1
    MAX_NODES          = 1
    INSTANCE_FAMILY    = CPU_X64_S
    AUTO_SUSPEND_SECS  = 120
    AUTO_RESUME        = TRUE
    COMMENT            = 'Development SPCS compute pool for ad-hoc dlt dev jobs. CPU_X64_S (2 vCPU / 8 GiB).';

GRANT USAGE   ON COMPUTE POOL DLT_DEV_POOL TO ROLE DLT_DEV_ROLE;
GRANT MONITOR ON COMPUTE POOL DLT_DEV_POOL TO ROLE DLT_DEV_ROLE;

-- ---------------------------------------------------------------------------
-- 2. Dev warehouse (single cluster -- concurrency isolation not needed for dev)
--
-- ENABLE_QUERY_ACCELERATION = FALSE is deliberate: a new Gen2 warehouse gets QAS
-- enabled by default at scale factor 2. See prod/02_compute.sql for the reasoning.
-- ---------------------------------------------------------------------------
CREATE WAREHOUSE IF NOT EXISTS DLT_DEV_WH
    WAREHOUSE_SIZE        = XSMALL
    WAREHOUSE_TYPE        = STANDARD
    GENERATION            = '2'             -- quotes are required; set =1 in a Gen1-only region
    MAX_CONCURRENCY_LEVEL = 8
    MIN_CLUSTER_COUNT     = 1
    MAX_CLUSTER_COUNT     = 1
    AUTO_SUSPEND          = 60
    AUTO_RESUME           = TRUE
    INITIALLY_SUSPENDED   = TRUE
    ENABLE_QUERY_ACCELERATION = FALSE
    COMMENT               = 'Gen2 single-cluster warehouse for dlt dev SQL execution.';

-- Confirm: SHOW WAREHOUSES LIKE 'DLT_DEV_WH'; read "resource_constraint" (not "type"),
-- expect STANDARD_GEN_2. To convert an existing warehouse, which IF NOT EXISTS will not do:
--   ALTER WAREHOUSE DLT_DEV_WH SET GENERATION = '2';


GRANT USAGE   ON WAREHOUSE DLT_DEV_WH TO ROLE DLT_DEV_ROLE;
GRANT OPERATE ON WAREHOUSE DLT_DEV_WH TO ROLE DLT_DEV_ROLE;
