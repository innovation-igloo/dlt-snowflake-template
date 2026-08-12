# dlt-snowflake-template

Registry-driven [dlt](https://dlthub.com) → Snowflake template. Define every pipeline once in a
runner package's `registries/*.yml`; the runner, SPCS task generator, and observability layer all
read from that single source of truth.

**What you get**

- Pipelines of any supported source type (SQL Database, REST API, in-code sample) sharing one
  SPCS compute pool (`DLT_POOL`) and one Gen2 multi-cluster warehouse (`DLT_WH`).
- Structured logs via `snowflake.telemetry` — every run is visible in your Snowflake event table.
- A control table (`DLT_DB.OPS._DLT_RUNS`) for run-level observability without external tooling.
- Full docs under `docs/development-gameplan/`.

---

## Quick-start

### 1 — Install

```bash
# dev + Postgres extras; add mssql/mysql/oracle as needed
pip install -e ".[dev,postgres]"
```

### 2 — Configure

Copy the secrets example and fill in real values:

```bash
cp .dlt/secrets.toml.example .dlt/secrets.toml
$EDITOR .dlt/secrets.toml
```

Review the shipped registries: `pipelines/api_batch/registries/` (`sample`) and
`pipelines/db_batch/registries/` (`pg_public`). Those two entries are the whole registry.
Add or edit pipeline entries there; do **not** hard-code credentials in the registry (use the
`secret:` prefix to reference a `secrets.toml` path instead).

Non-secret defaults (log level, SQL backend) live in `.dlt/config.toml`.

### 3 — Run locally

List all registered pipelines:

```bash
python -m pipelines.run --list
```

Dry-run against DuckDB (no Snowflake credentials needed):

```bash
DLT_DESTINATION=duckdb python -m pipelines.run pg_public
```

Run a single pipeline to Snowflake:

```bash
python -m pipelines.run pg_public
```

To load to Snowflake from your laptop **without** filling in `.dlt/secrets.toml`, reuse an
existing `snow` CLI connection — its auth (password, key-pair, PAT, or `externalbrowser`)
is mapped to dlt env vars for that run only, so `connections.toml` stays the single source
of truth:

```bash
make run-snowflake NAME=pg_public                 # uses your default snow connection -> DLT_DEV_DB.DEV_<user>
make run-snowflake NAME=pg_public CONN=my-conn SF_DATABASE=DLT_PROD_DB DATASET=RAW
# inspect what it would export (eval to load into your own shell):
eval "$(make snow-env CONN=my-conn)"
```

Run all pipelines:

```bash
python -m pipelines.run --all
```

Override log level for a single run:

```bash
LOG_LEVEL=DEBUG python -m pipelines.run sample
```

---

## Deploy to SPCS (7-phase)

### Phase 1-5 — Snowflake infrastructure

The account is split into a shared **control plane** (`DLT_DB`: registry table, image
repo, spec stage) plus isolated data databases: **`DLT_DEV_DB`** (ad-hoc, per-developer
`DEV_<user>` schemas) and **`DLT_PROD_DB`** (scheduled loads into `RAW`). Dev and prod
get their own compute (`DLT_DEV_POOL`/`DLT_DEV_WH` vs `DLT_POOL`/`DLT_WH`) and roles
(`DLT_DEV_ROLE` vs `DLT_LOADER_ROLE`).

**Development is the primary path** — this template exists to get developers building
pipelines in an isolated Snowflake sandbox. Run the shared base once, then set up dev.
Production is a **separate, customer-tailored flow** you stand up later, once you know the
customer's scheduling, sizing, and governance needs.

```bash
# 1. Shared control plane (run once). Add CONFIRM=1 to actually apply.
make setup-base CONFIRM=1     # sql/base/*  -> roles, DLT_DB, registry, spec stage, image repo

# 2. Development (primary): ad-hoc runs -> DLT_DEV_DB.DEV_<user>
make setup-dev  CONFIRM=1     # sql/dev/*   -> DLT_DEV_DB, DLT_DEV_POOL, DLT_DEV_WH
#   then grant the dev role to developers: GRANT ROLE DLT_DEV_ROLE TO USER <login>;

# 3. Production (later, tailor sql/prod/* to the customer first): scheduled Tasks -> DLT_PROD_DB.RAW
make setup-prod CONFIRM=1     # sql/prod/01_prod_db, 02_compute, 03_service_user
#   optional, edit placeholders first: sql/prod/03b_service_user_oidc.sql (keyless CI/CD)

# 4. Observability (optional, and it changes account state): parsed logs, metrics
#    and a run history for every pipeline. See the sql/ops/01_event_table.sql header.
make setup-ops  CONFIRM=1     # sql/ops/*   -> DLT_OPS_WH, DLT_EVENTS, run tables, refresh task
```

> **`setup-ops` rebinds the account event table.** An account has exactly one, so
> `ALTER ACCOUNT SET EVENT_TABLE` silently stops whatever was reading the previous one.
> Check what you would be replacing before running it:
>
> ```bash
> snow sql -q "SHOW PARAMETERS LIKE 'EVENT_TABLE' IN ACCOUNT;"
> ```
>
> The target refuses to run without `CONFIRM=1` and prints the same warning. Skip this
> step entirely if you only want pipelines; nothing else in the template depends on it,
> except `ops-dashboard/`, which reads the objects it creates.

Or run the files under `sql/base`, `sql/dev`, `sql/prod`, `sql/ops` directly in Snowsight in
filename order.

Each script switches to the least-privilege admin role it needs (`USE ROLE`): roles and
users are created as `USERADMIN`, all databases/schemas/warehouses/pools/stages as
`SYSADMIN` (which then grants to the functional roles), and `ACCOUNTADMIN` is used only
for `EXECUTE TASK ON ACCOUNT` (`base/02`). Run setup as an operator who can assume all
three (e.g. connect as `ACCOUNTADMIN`, which inherits them).


### Phase 6 — Build and push the image

```bash
docker build -f deploy/spcs/Dockerfile -t dlt-pipeline:latest .
docker tag dlt-pipeline:latest \
  <orgname>-<account>.registry.snowflakecomputing.com/DLT_DB/DEPLOY/IMAGES/dlt-pipeline:latest
docker push \
  <orgname>-<account>.registry.snowflakecomputing.com/DLT_DB/DEPLOY/IMAGES/dlt-pipeline:latest
```

### Phase 7 — Generate and activate tasks

```bash
python -m deploy.tasks.generate_tasks > 07_tasks.sql   # renders SQL from every package's registries/
# Review 07_tasks.sql, then run it in Snowsight.
```

Each **scheduled** pipeline gets its own Task. Neither shipped pipeline sets `schedule`, so a
fresh clone generates no Tasks at all: the template deliberately creates nothing that consumes
credits on a timer. Add `schedule` (plus `secret`, `env_var` and `external_access`) to a registry
entry, re-run the generator, then resume that pipeline's Task in Snowsight:

```sql
ALTER TASK dlt_task_<pipeline> RESUME;
```

---

## Develop in Snowflake

Rather than wiring source credentials into a local `.dlt/secrets.toml`, you can develop
entirely in Snowflake: an SPCS job runs the pipeline in a container and loads into your own
isolated `DLT_DEV_DB.DEV_<snowflake_user>` schema. The bundled `sample` pipeline is an
in-code generator, so it needs **no source secret** — the quickest proof the path works.

```bash
make setup-base CONFIRM=1     # once (shared control plane)
make setup-dev  CONFIRM=1     # once (DLT_DEV_DB + dev compute + DLT_DEV_ROLE)

# One-time prep for the container path:
make image-push               # build + push the image to DLT_DB.DEPLOY.IMAGES
make sync-apply               # sync registry -> DLT_DB.OPS.PIPELINE_REGISTRY (the container reads this)
make dev-spec-upload          # upload the dev spec templates to @DLT_DB.DEPLOY.SPECS
make dev-pool-status          # wait until DLT_DEV_POOL is ACTIVE/IDLE

# Smoke test — no source secret needed:
make run-spcs NAME=sample      # SPCS -> DLT_DEV_DB.DEV_<snowflake_user>

# Real source (a pipeline you add): bind its credential from a Snowflake SECRET.
# `my_api` is the placeholder section in .dlt/secrets.toml.example; substitute your own.
make run-spcs NAME=my_api \
  SECRET=DLT_DB.OPS.MY_API_TOKEN \
  ENVVAR=SOURCES__MY_API__TOKEN   # add EAI=<name> for external egress
```

How it chains together: for a real source the dev spec binds the Snowflake SECRET into the
container env var named by `ENVVAR`; `pipelines/run.py` resolves any `secret:<path>` in the
registry through `dlt.secrets`, which reads that env var. `DLT_DATASET` (defaulting to
`DEV_<snowflake_user>` from your connection) sends the load to your isolated schema. Clean
up when done: `DROP SCHEMA IF EXISTS DLT_DEV_DB.DEV_<user>;`.

> The `CREATE SECRET` SQL and the External Access Integration live in
> `sql/sources/<name>/`, generated per source so nobody inherits an integration pointed at
> somebody else's API:
>
> ```bash
> make new-source NAME=weather HOST=api.weather.example   # scaffolds SQL + a registry stub
> make setup-source SOURCE=weather CONFIRM=1              # applies the two DBs, the EAI, the secret
> ALTER SECRET DLT_DB.OPS.WEATHER_API_KEY SET SECRET_STRING = '<key>';   -- no DDL can do this
> ```
>
> The generator wires five names together across four files. See
> [sql/sources/README.md](sql/sources/README.md) for what has to agree and why.


---

## CDC (Snowpipe Streaming)

Alongside the batch pipelines, `pipelines/cdc/` adds a **continuous** change-data-capture
path: it streams source changes into Snowflake with sub-minute latency via the
**Snowpipe Streaming SDK**, then a Dynamic Table applies merge + delete. It shares
this repo's image, Makefile, deploy, and observability, but has its own registry
(`pipelines/cdc/config/registry.yml`) and runs as a long-running SPCS **service** rather
than a scheduled Task.

Verified source: **MySQL / Amazon RDS** (binlog). Postgres / SQL Server / generic
adapters ship as unverified reference templates.

```bash
make cdc-list                              # list CDC pipelines
export SOURCE_PASSWORD=...                  # source DB password (${SOURCE_PASSWORD})
make cdc-reset NAME=orders_cdc              # baseline capture position to source head
make cdc-run   NAME=orders_cdc DURATION=0   # stream locally (Ctrl-C to stop)

# In Snowflake (continuous SPCS service):
make cdc-spec-upload
make cdc-service-up NAME=orders_cdc KEY_SECRET=DLT_DB.OPS.CDC_KEY \
  SRC_SECRET=DLT_DB.OPS.CDC_SRC_PW EAI=CDC_MYSQL_EAI
```

See **[`pipelines/cdc/README.md`](pipelines/cdc/README.md)** for the change-record
contract, the `sql/cdc/` object setup, key-pair auth, and tuning.

---

## CI/CD (GitHub Actions + OIDC)

Two workflows ship in `.github/workflows/`:

- **`ci.yml`** — offline checks on every push/PR: lint, import/compile, `run --list`, and the DuckDB smoke + unit tests. No Snowflake connection.
- **`deploy.yml`** — the repeatable deploy. **Manual only** (run it from the Actions tab / `workflow_dispatch`) so it never fails before Snowflake auth is configured. Gated to the `deploy` GitHub environment, it authenticates with a **GitHub OIDC token** (no stored keys) via the official [`snowflakedb/snowflake-actions`](https://github.com/snowflakedb/snowflake-actions) action, then:
  1. `snow connection test -x`
  2. `registry_sync --emit-sql --prune` → `snow sql -f` (syncs every `registries/*.yml` into `OPS.PIPELINE_REGISTRY`)
  3. uploads `dlt_job.tmpl.yaml` to `@DLT_DB.DEPLOY.SPECS`
  4. `generate_tasks` → `snow sql -f` (creates/updates the per-pipeline Tasks)

Because the sync and task generation emit plain SQL, the whole deploy runs on the OIDC `snow` auth alone — the runner needs **no Python-connector credentials**.

**Setup:**

1. Run `sql/prod/03b_service_user_oidc.sql` to create the keyless `DLT_DEPLOYER` service user. Set its `WORKLOAD_IDENTITY` subject to match your repo/environment (e.g. `repo:<owner>/<repo>:environment:deploy`).
2. In repo settings, add secret `SNOWFLAKE_ACCOUNT` and variables `SNOWFLAKE_USER` (`DLT_DEPLOYER`), `SNOWFLAKE_ROLE` (`DLT_LOADER_ROLE`), `SNOWFLAKE_WAREHOUSE` (`DLT_WH`).
3. Create a `deploy` environment (add required reviewers to gate production).

Preview the sync SQL locally without a connection:

```bash
python -m pipelines.registry_sync --emit-sql --prune
```

---

## Project layout

```
.
├── pipelines/
│   ├── run.py            # THE entry point: python -m pipelines.run <name>
│   │                     #   dispatches to the package claiming the pipeline's source
│   ├── registry_sync.py  # sync ALL packages' registries -> OPS.PIPELINE_REGISTRY
│   ├── common/           # shared by every runner package + cdc
│   │   ├── models.py          # registry shape, validation, YAML + table loading
│   │   │                      #   import-free: no dlt, no connector (CI asserts it)
│   │   ├── runner.py          # secrets, execution, run recording, selection, CLI
│   │   ├── registry_store.py  # table-backed registry (control plane)
│   │   ├── observability.py   # structured logs + OPS._DLT_RUNS collector
│   │   └── snowflake_session.py  # connect() + in_spcs() (OAuth in SPCS, env vars external)
│   ├── api_batch/        # REST API + in-code sources (run-to-completion)
│   │   ├── run.py             # SUPPORTED_SOURCES + build_source, nothing else
│   │   ├── sample_source.py   # zero-dependency in-code source
│   │   └── registries/        # sample-registry.yml
│   ├── db_batch/         # relational sources via sql_database (run-to-completion)
│   │   ├── run.py             # SUPPORTED_SOURCES + build_source, nothing else
│   │   └── registries/        # postgres-registry.yml
│   └── cdc/              # CDC + Snowpipe Streaming (continuous; see cdc/README.md)
│       ├── config/registry.yml   # CDC pipeline registry (CDCSpec)
│       ├── cdc_config.py      # typed loader; delegates per-source validation
│       ├── run_cdc.py         # runner: python -m pipelines.cdc.run_cdc <name>
│       ├── streaming_writer.py    # Snowpipe Streaming SDK writer
│       ├── checkpoint_store.py    # durable position (file local / table in SPCS)
│       └── sources/           # one package per source
│           ├── base.py            # CDCAdapter contract
│           ├── mysql/             # verified (adapter.py + config.py + README.md)
│           ├── postgres/          # reference (unverified)
│           ├── sqlserver/         # reference (unverified)
│           └── generic/           # reference (unverified)
├── sql/                  # base/dev/prod bootstrap DDL
│   ├── sources/          # PER-SOURCE DDL: two DBs + EAI + secret, one dir per upstream
│   │                     #   generated by `make new-source`; see sql/sources/README.md
│   └── cdc/              # CDC setup DDL + object_templates/ (landing/pipe/DT)
├── deploy/
│   ├── spcs/             # Dockerfile, dlt_job.tmpl.yaml, dlt_dev_job*.tmpl.yaml, cdc_service.tmpl.yaml
│   └── tasks/            # generate_tasks.py (one CREATE TASK per pipeline)
├── tests/                # DuckDB smoke test + config unit tests (no Snowflake needed)
├── tools/                # new_source.py (scaffold a source), build_plan.py (plan -> HTML)
├── docs/development-gameplan/   # this gameplan site
├── .dlt/
│   ├── config.toml       # non-secret defaults (committed)
│   └── secrets.toml.example  # template (committed); copy → secrets.toml
├── .github/workflows/       # ci.yml (offline checks) + deploy.yml (OIDC deploy)
└── pyproject.toml
```

### Adding a source type

A runner package owns exactly two things: the source types it claims
(`SUPPORTED_SOURCES`) and how to build them (`build_source`). Everything else comes from
`pipelines/common/`. To add one:

1. Create `pipelines/<name>/` with `run.py` and `registries/`.
2. Add its source type(s) to `ALL_SOURCES` in `pipelines/common/models.py`.
3. Add the package to `REGISTRY_PACKAGES` in the same file.

Nothing else changes. In particular the Dockerfile, the Task DDL and the Makefile keep
pointing at `pipelines.run`, which is the property that makes this cheap: a Dockerfile
edit costs an image rebuild and a Task DDL edit costs a re-apply.
`tests/test_packages.py` fails if a source ends up claimed twice or not at all.

### Adding a source

That is a different thing from adding a source *type*, and it needs no code at all:

```bash
make new-source NAME=weather HOST=api.weather.example
```

That writes `sql/sources/weather/` (two databases, an external access integration, an
API-key secret) and `pipelines/api_batch/registries/weather-registry.yml`, with the five
names that have to agree already wired together. Then:

```bash
make setup-source SOURCE=weather CONFIRM=1
ALTER SECRET DLT_DB.OPS.WEATHER_API_KEY SET SECRET_STRING = '<key>';
make run-local NAME=weather_example  # DuckDB, no Snowflake
```

See [sql/sources/README.md](sql/sources/README.md) for what the generator cannot guess.

---

## What reads this data should know

Two constraints this repo imposes on whatever consumes its output. Both are cheap to design
around and expensive to discover late.

**dlt creates a `RAW_STAGING` schema alongside `RAW`.** Merge and replace dispositions load
through it, so it appears in the destination database whether or not you asked for it. A
downstream project must therefore **not** name a layer `STAGING` — the collision is silent until
two tools disagree about who owns a schema. Use `PREP`, `INTERMEDIATE` or similar.

**`_dlt_load_id` is an epoch float, not a timestamp.** It is on every loaded row, which makes it
the cheapest freshness signal available — no join against `OPS._DLT_LOADS` required:

```sql
SELECT MAX(TO_TIMESTAMP_TZ(_dlt_load_id::FLOAT::NUMBER)) AS last_loaded_at
FROM DLT_PROD_DB.RAW_SAMPLE.ORDERS;
```

Comparing `_dlt_load_id` as a string sorts correctly today and breaks whenever the integer part
changes width, so cast it.

## Runbooks

Three runbooks, split by where the work actually runs. The split matches the three run targets
one-to-one, so if you know which of the three you are doing, you know which file to open.

| Runbook | Runner | Targets |
|---|---|---|
| [MAKE-COMMANDS.md](MAKE-COMMANDS.md) | your laptop | `run-local`, `run-snowflake` |
| [MAKE-COMMANDS-SPCS.md](MAKE-COMMANDS-SPCS.md) | a Snowflake container, by hand | `run-spcs` |
| [MAKE-COMMANDS-PROD.md](MAKE-COMMANDS-PROD.md) | a scheduled Snowflake Task | `deploy`, `tasks-resume` |

Each covers selection flags, how to verify a load, and a symptom/cause/fix table for that runner.
`make help` lists every target.

[AGENTS.md](AGENTS.md) is the equivalent for an AI coding agent: the layout, the constraints that
are load-bearing rather than stylistic, and how to verify a change in this repo. Worth reading
before a large refactor whether or not an agent is involved.

## Further reading

See `docs/development-gameplan/` for architecture decisions, schema conventions, and the full
SPCS deployment guide.
