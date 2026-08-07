-- =============================================================================
-- sql/sources/github/03_secrets.sql
-- Purpose : The Snowflake SECRET the scheduled `github_issues` job mounts as an
--           environment variable, keeping the token out of the image and out of git.
-- Run as  : SYSADMIN (owns DLT_DB.OPS).
-- Apply   : make setup-source SOURCE=github CONFIRM=1
--
-- The secret OBJECT lives in the DLT_DB control plane, shared across environments, but
-- its DEFINITION belongs to one source.
--
-- HOW THE NAMES CONNECT. The container binds this secret to an env var, and dlt resolves
-- a `secret:<dotted.path>` value in the registry config from that env var by uppercasing
-- the path and replacing dots with double underscores:
--
--     registry config : token: "secret:sources.github_issues.token"
--     env var         : SOURCES__GITHUB_ISSUES__TOKEN
--     registry fields : secret: DLT_DB.OPS.GITHUB_TOKEN
--                       env_var: SOURCES__GITHUB_ISSUES__TOKEN
--
-- All four are wired in pipelines/api_batch/registries/github-registry.yml. Change one
-- and change all of them, or the container raises KeyError from dlt.secrets.
--
-- Note the SECRET object name (GITHUB_TOKEN) does NOT have to match the env var, and
-- deliberately does not here: the object is named after the source, the env var after the
-- pipeline's config path. The registry's `secret` and `env_var` fields are what tie them
-- together, which is why both are recorded rather than derived.
-- =============================================================================

USE ROLE SYSADMIN;

-- THIS DOES NOT SET A USABLE TOKEN, AND CANNOT.
--
-- `IF NOT EXISTS` makes the statement a no-op after the first run, so whatever value it
-- writes is pinned until somebody runs the ALTER below. Re-applying this file does not
-- fix a wrong token; it silently does nothing. The object still has to be created here
-- because the GRANTs need it to exist.
--
-- The placeholder is deliberately NOT token-shaped. A plausible-looking dummy fails at
-- the API with a 401, which reads like an expired credential rather than an unset one.
CREATE SECRET IF NOT EXISTS DLT_DB.OPS.GITHUB_TOKEN
    TYPE          = GENERIC_STRING
    SECRET_STRING = 'UNSET-RUN-THE-ALTER-BELOW'
    COMMENT       = 'GitHub API token for the github_issues example. Set via ALTER.';

-- REQUIRED on every account this is applied to. The scheduled pipeline cannot work until
-- it runs:
--
--     ALTER SECRET DLT_DB.OPS.GITHUB_TOKEN SET SECRET_STRING = '<a GitHub PAT>';
--
-- A secret cannot be read back, so no query proves it is right. The only test is a run.
--
-- READ, not just USAGE. Mounting a secret into a container reads its value, which needs
-- READ; USAGE only permits referencing it. Granting USAGE alone fails at
-- EXECUTE JOB SERVICE time with "does not exist or not authorized", which reads like a
-- typo in the name rather than a missing grant.
GRANT READ  ON SECRET DLT_DB.OPS.GITHUB_TOKEN TO ROLE DLT_DEV_ROLE;
GRANT READ  ON SECRET DLT_DB.OPS.GITHUB_TOKEN TO ROLE DLT_LOADER_ROLE;
GRANT USAGE ON SECRET DLT_DB.OPS.GITHUB_TOKEN TO ROLE DLT_DEV_ROLE;
GRANT USAGE ON SECRET DLT_DB.OPS.GITHUB_TOKEN TO ROLE DLT_LOADER_ROLE;
