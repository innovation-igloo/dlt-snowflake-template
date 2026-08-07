-- =============================================================================
-- prod/02_compute.sql
-- Purpose : Create the PRODUCTION compute -- an SPCS compute pool (runs the dlt
--           container) and a Gen2 multi-cluster warehouse (runs MERGE/COPY) --
--           and grant them to DLT_LOADER_ROLE.
-- Run as  : SYSADMIN. Creating a compute pool needs the account-level CREATE
--           COMPUTE POOL privilege; grant it to SYSADMIN once (see the commented
--           ACCOUNTADMIN line below) if your SYSADMIN does not already have it.
-- Prerequisites : base/01_roles.sql.
-- Cost note: CPU_X64_S = 0.11 credits/hr per node. SPCS bills in 1-minute
--            increments with a 5-minute minimum per job run. MAX_NODES caps
--            concurrent jobs; adjust to your concurrency needs.
--
-- Edition/region notes:
--   Multi-cluster (MIN != MAX) requires Enterprise Edition or higher.
--   On Standard Edition set MIN_CLUSTER_COUNT = MAX_CLUSTER_COUNT = 1.
--
-- Gen2 notes (GENERATION = '2'):
--   THE QUOTES ARE REQUIRED. `GENERATION = 2` is rejected at compile time with
--   "invalid value [2] for parameter 'GENERATION'", which is a clear enough error but
--   an easy one to write given every other numeric property here is unquoted.
--
--   SET IT EXPLICITLY, do not rely on the default. The documented default is '2',
--   but it is conditional: it depends on Gen2 support in your region AND on whether
--   your organization was created after Gen2 became available there. An older org in
--   a Gen2 region can still default to Gen1. Naming it removes the question.
--
--   Unavailable in these regions -- use GENERATION = '1' there:
--     AWS EU (Zurich)                          eu-central-2
--     AWS Africa (Cape Town)                   af-south-1
--     GCP Middle East Central2 (Dammam)        me-central2
--     Azure US Gov Virginia                    and its FedRAMP High Plus variant
--
--   Gen2 does not support WAREHOUSE_SIZE X5LARGE or X6LARGE (max is X4LARGE). This
--   warehouse is XSMALL, so that only matters if you scale it up later.
--
--   GENERATION applies only to WAREHOUSE_TYPE = STANDARD. It cannot be combined with
--   Snowpark-optimized warehouses, and specifying GENERATION and RESOURCE_CONSTRAINT
--   with values that disagree is an error rather than a precedence rule.
--
--   ACCOUNT REPLICATION: if you replicate warehouses, every secondary region must also
--   support Gen2 or these warehouses may fail to resume after a failover. Test a resume
--   in the secondary before relying on it.
-- =============================================================================

-- One-time, only if SYSADMIN lacks the privilege (uncomment and run as ACCOUNTADMIN):
--   USE ROLE ACCOUNTADMIN;
--   GRANT CREATE COMPUTE POOL ON ACCOUNT TO ROLE SYSADMIN;

USE ROLE SYSADMIN;

-- ---------------------------------------------------------------------------
-- 1. SPCS compute pool
-- ---------------------------------------------------------------------------
CREATE COMPUTE POOL IF NOT EXISTS DLT_POOL
    MIN_NODES          = 1
    MAX_NODES          = 3
    INSTANCE_FAMILY    = CPU_X64_S
    AUTO_SUSPEND_SECS  = 300
    AUTO_RESUME        = TRUE
    COMMENT            = 'Production SPCS compute pool for dlt job services. CPU_X64_S (2 vCPU / 8 GiB).';

GRANT USAGE   ON COMPUTE POOL DLT_POOL TO ROLE DLT_LOADER_ROLE;
GRANT MONITOR ON COMPUTE POOL DLT_POOL TO ROLE DLT_LOADER_ROLE;

-- ---------------------------------------------------------------------------
-- 2. Load warehouse (Gen2 multi-cluster)
--
-- ENABLE_QUERY_ACCELERATION = FALSE is a deliberate override, not a no-op. Snowflake
-- turns QAS ON by default for a NEW Gen2 warehouse, at QUERY_ACCELERATION_MAX_SCALE_FACTOR
-- = 2, so leaving it unset here would silently opt this warehouse into leased compute.
-- dlt's SQL is MERGE and COPY rather than large scans, so QAS has little to accelerate.
-- Set it TRUE if your loads turn out to be scan-heavy, and measure before you keep it.
-- ---------------------------------------------------------------------------
CREATE WAREHOUSE IF NOT EXISTS DLT_WH
    WAREHOUSE_SIZE        = XSMALL
    WAREHOUSE_TYPE        = STANDARD
    GENERATION            = '2'             -- quotes are required; set =1 in a Gen1-only region
    MAX_CONCURRENCY_LEVEL = 8
    MIN_CLUSTER_COUNT     = 1
    MAX_CLUSTER_COUNT     = 3               -- set =1 on Standard Edition
    SCALING_POLICY        = 'STANDARD'
    AUTO_SUSPEND          = 60
    AUTO_RESUME           = TRUE
    INITIALLY_SUSPENDED   = TRUE
    ENABLE_QUERY_ACCELERATION = FALSE
    COMMENT               = 'Gen2 multi-cluster warehouse for dlt SQL execution (MERGE, COPY, schema inference).';

-- Confirm the generation:
--   SHOW WAREHOUSES LIKE 'DLT_WH';
-- Read the "resource_constraint" column, NOT "type". `type` reads STANDARD for both
-- generations, so it can never tell them apart. Expect STANDARD_GEN_2. An empty value
-- means the property was never set on this warehouse, which is not the same as Gen1.
-- The setting is not exposed in the INFORMATION_SCHEMA warehouse views at all.
--
-- IF NOT EXISTS DOES NOT UPGRADE AN EXISTING WAREHOUSE. If DLT_WH was created before
-- this line was added, re-running this file is a no-op and it stays on Gen1 while the
-- COMMENT above claims otherwise. Convert it explicitly:
--   ALTER WAREHOUSE DLT_WH SET GENERATION = '2';
-- Convert it while SUSPENDED to avoid paying for both sets of compute resources at once:
-- an unsuspended conversion runs existing queries on Gen1 to completion while new queries
-- start on Gen2, and the warehouse will not auto-suspend during that overlap.
-- Note that ALTERing Gen1 -> Gen2 does NOT enable QAS, which is the behaviour we want here.

GRANT USAGE   ON WAREHOUSE DLT_WH TO ROLE DLT_LOADER_ROLE;
GRANT OPERATE ON WAREHOUSE DLT_WH TO ROLE DLT_LOADER_ROLE;
