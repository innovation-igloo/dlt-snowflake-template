# Makefile for dlt-snowflake-template
#
# Quickstart for a new machine:
#   make setup                 # doctor + install (uv) + secrets bootstrap
#   make list                  # show pipelines in every package's registries/
#   make run-local NAME=sample # load a pipeline locally to DuckDB
#
# Dependency management uses `uv`. `make install` runs `uv sync` (creates .venv
# and uv.lock); every other Python target runs through `uv run`, which keeps the
# environment in sync automatically.

UV          ?= uv
EXTRAS      ?= dev                                   # space-separated: EXTRAS="dev postgres"
EXTRA_FLAGS := $(foreach e,$(EXTRAS),--extra $(e))
UV_RUN      := $(UV) run $(EXTRA_FLAGS)
# CDC subsystem env (snowpipe-streaming + mysql). Own line: an inline '#' would
# bake trailing spaces into the value.
UV_RUN_CDC  := $(UV) run --extra cdc

# default destination for `make run-local`
DEST        ?= duckdb
# Where `make run-local` writes its DuckDB file. Every local pipeline shares this ONE database
# and keeps its own dataset, so they land as separate SCHEMAS inside it and can be joined
# locally. Per-pipeline files (the old default) did not allow that, and left a scatter of
# *.duckdb in the repo root.
#
# Passed as an env var rather than set in .dlt/config.toml, because dlt classes a
# destination credential as a secret and refuses to read one from config.toml. Keeping it
# here also means a fresh clone needs no secrets file to run locally.
#
# The path is relative to the repo root: dlt resolves it against the run context's local
# directory, not the current working directory.
DUCKDB_PATH ?= duck-db/local.duckdb
# space-separated subset of NAME's resources: RESOURCE="customers orders". Empty = all.
RESOURCE    ?=
RES_FLAGS   := $(foreach r,$(RESOURCE),--resource $(r))
# space-separated query-param overrides for a backfill, e.g. PARAM="since=2024-01-01".
# A bare KEY=VALUE applies to the single selected RESOURCE. Prefix it to name a different
# one, which is what a parent-child pipeline needs since the filter belongs on the resource
# that lists the parents:
#   PARAM="issues:state=all"
# Single-quoted below so the shell does not treat brackets as a glob.
PARAM       ?=
PARAM_FLAGS := $(foreach p,$(PARAM),--param '$(p)')
NAME        ?=                                       # pipeline name for the run-* targets
GROUP       ?=                                       # or a pipeline group for run-local
DURATION    ?= 60                                    # cdc-run stream seconds (0 = forever)

SNOW_CONN   ?=                                       # optional named snow connection

# THREE SNOW INVOCATIONS, ONE PER ROLE. Which role a command runs as is not cosmetic: it
# decides who OWNS what gets created, and ownership is far more awkward to change afterwards
# than to get right the first time.
#
#   SNOW         your connection's default role. For DDL only, where the .sql file picks its
#                own role with USE ROLE (SYSADMIN / USERADMIN / ACCOUNTADMIN).
#   SNOW_DEV     DLT_DEV_ROLE. Ad-hoc dev jobs and the schemas they create.
#   SNOW_LOADER  DLT_LOADER_ROLE. Anything production owns or writes.
#
# SNOW_LOADER exists for two distinct reasons, worth keeping straight:
#
#   OWNERSHIP. A Snowflake Task runs with the privileges of its OWNER. Applying tasks.sql as
#   SYSADMIN would make every scheduled load run as SYSADMIN, and fixing that later means a
#   GRANT OWNERSHIP per Task rather than a re-run.
#
#   PROVING THE GRANT. sync-apply and the spec uploads confer no ownership, but their
#   privileges (INSERT/UPDATE/DELETE on PIPELINE_REGISTRY, WRITE on @DEPLOY.SPECS) are granted
#   to DLT_LOADER_ROLE alone. Running them as SYSADMIN succeeds by INHERITANCE without ever
#   exercising the grant, so a missing one stays hidden until CI, which authenticates as
#   DLT_DEPLOYER with no inheritance at all.
PROD_ROLE   ?= DLT_LOADER_ROLE
SNOW        := snow sql $(if $(SNOW_CONN),--connection $(SNOW_CONN),)
SNOW_LOADER := snow sql --role $(PROD_ROLE) $(if $(SNOW_CONN),--connection $(SNOW_CONN),)

# Develop-in-Snowflake knobs (see the "Develop in Snowflake" targets)
DEV_ROLE    ?= DLT_DEV_ROLE                          # role dev jobs run under
DEV_WH      ?= DLT_DEV_WH                             # warehouse the dev role can use
SNOW_DEV    := snow sql --role $(DEV_ROLE) $(if $(SNOW_CONN),--connection $(SNOW_CONN),)
DATASET     ?=                                       # dev schema; empty => DEV_<snowflake_user> from your snow connection
SECRET      ?=                                       # e.g. DLT_DB.OPS.PG_PUBLIC_CRED
ENVVAR      ?=                                       # e.g. SOURCES__PG_PUBLIC__CREDENTIALS
EAI         ?=                                       # optional External Access Integration
SPECS_STAGE := @DLT_DB.DEPLOY.SPECS

# CDC-in-SPCS service knobs (see the "CDC in Snowflake" targets)
CDC_POOL    ?= DLT_POOL                              # compute pool the CDC service runs on
KEY_SECRET  ?=                                       # SECRET holding the RSA private-key PEM body
SRC_SECRET  ?=                                       # SECRET holding the source DB password

# Laptop -> Snowflake auth reused from a `snow` CLI connection (no secrets.toml)
CONN        ?=                                       # snow connection name (blank = default_connection_name)
# Destination DB override for run-snowflake. EMPTY by default: the database is a
# per-pipeline property resolved from the registry (`database: SALES` -> SALES_DEV_DB), so
# this exists only to force a target, which is also the only way to use GROUP= when a group's
# pipelines could disagree about where they load.
SF_DATABASE ?=

# SPCS image build/push. Docker refs must be lowercase; keep these values free of
# trailing spaces (Make keeps whitespace before an inline '#', which corrupts the tag).
IMAGE       ?= dlt-pipeline:latest
IMAGE_REPO  := /dlt_db/deploy/images

# `snow` takes --connection as a SUBCOMMAND option, not a top-level one, so the flag
# cannot be baked in ahead of the subcommand the way it can for `snow sql` above.
#   snow --connection X spcs image-registry login   -> "No such option: --connection"
#   snow spcs image-registry login --connection X   -> works
# Hence a separate suffix appended at each call site. This fails ONLY when SNOW_CONN
# is set, which is why it survived: with the default connection the prefix is empty
# and every one of these commands works.
SNOW_CLI      := snow
SNOW_CLI_CONN := $(if $(SNOW_CONN),--connection $(SNOW_CONN),)

DOCS_DIR    := docs/development-gameplan

# Terminal banner helper: `@$(call hdr,message)` prints a bold cyan section header.
# (Keep messages comma-free -- commas split $(call) arguments.)
define hdr
printf '\n\033[1;36m== %s ==\033[0m\n' "$(1)"
endef

# Load a `snow` connection's credentials into the environment, or STOP.
#
# DO NOT WRITE THIS AS `eval "$$($(UV_RUN) python -m deploy.snow_env $(CONN))"`.
# Command substitution captures stdout ONLY. When snow_env fails it writes its diagnostic to
# stderr and prints nothing, so the expression collapses to `eval ""`, which SUCCEEDS. The
# recipe then continues with no credentials at all and the failure surfaces much later as an
# authentication error against the wrong identity, or a silent load into the wrong place.
#
# So: capture, CHECK THE STATUS, then eval.
define snow_env_or_die
exports="$$($(UV_RUN) python -m deploy.snow_env $(CONN))"; rc=$$?; \
  if [ $$rc -ne 0 ]; then \
    printf '\033[0;31m✗ could not read snow connection %s\033[0m\n' "$${CONN:-<default>}"; \
    printf '  try: make snow-env CONN=<name>\n'; \
    exit $$rc; \
  fi; \
  eval "$$exports"
endef

# Resolve which database a pipeline loads into by ASKING THE REGISTRY, not by accepting a
# variable. A stale `export SF_DATABASE=...` in a shell would otherwise silently land one
# source's data in another source's database, which is exactly what the `database` stem in the
# registry exists to make unrepresentable. $(1) is the pipeline name, $(2) is DEV or PROD.
define resolve_db_or_die
db="$$(DLT_REGISTRY_SOURCE=yaml $(UV_RUN) python -m pipelines.common.models --database $(1) --env $(2))"; rc=$$?; \
  if [ $$rc -ne 0 ] || [ -z "$$db" ]; then \
    printf '\033[0;31m✗ could not resolve the database for pipeline %s\033[0m\n' "$(1)"; \
    exit 1; \
  fi
endef

.DEFAULT_GOAL := help

.PHONY: help doctor install secrets setup \
        test test-config lint fmt list \
        plan \
        run-local run-snowflake run-spcs \
        cdc-list cdc-reset cdc-run \
        cdc-spec-upload cdc-service-up cdc-service-status cdc-service-down \
        docs-install docs-dev docs-build \
        sync-sql tasks-sql tasks-resume-sql emit \
        setup-base setup-dev setup-prod setup-ops setup-source new-source \
        image-build image-login image-push \
        dev-spec-upload dev-pool-status snow-env \
        sync-apply tasks-apply tasks-resume deploy \
        clean clean-docs

help: ## Show this help
	@awk 'BEGIN {FS = ":.*##"; printf "\nUsage: make \033[36m<target>\033[0m\n"} \
		/^[a-zA-Z0-9_.-]+:.*?##/ { printf "  \033[36m%-16s\033[0m %s\n", $$1, $$2 } \
		/^##@/ { printf "\n\033[1m%s\033[0m\n", substr($$0, 5) }' $(MAKEFILE_LIST)
	@echo ""

##@ Environment setup

doctor: ## Check required tooling (uv, docker, snow, node)
	@echo "Checking tooling..."
	@command -v uv     >/dev/null 2>&1 && echo "  uv:     $$(uv --version)"            || echo "  uv:     MISSING  (install: https://docs.astral.sh/uv/)"
	@command -v docker >/dev/null 2>&1 && echo "  docker: $$(docker --version)"        || echo "  docker: missing  (only needed to build/push the image)"
	@command -v snow   >/dev/null 2>&1 && echo "  snow:   $$(snow --version 2>&1 | head -1)" || echo "  snow:   missing  (only needed for live Snowflake apply)"
	@command -v node   >/dev/null 2>&1 && echo "  node:   $$(node --version)"          || echo "  node:   missing  (only needed for the docs site)"
	@echo "uv provisions Python >=3.11 automatically from pyproject.toml."

install: ## Install deps into .venv via uv (EXTRAS="dev postgres")
	$(UV) sync $(EXTRA_FLAGS)

secrets: ## Create .dlt/secrets.toml from the example if it does not exist
	@if [ -f .dlt/secrets.toml ]; then \
		echo ".dlt/secrets.toml already exists - leaving it untouched."; \
	else \
		cp .dlt/secrets.toml.example .dlt/secrets.toml; \
		echo "Created .dlt/secrets.toml. You usually don't need to fill the Snowflake"; \
		echo "destination block: 'make run-local' loads to DuckDB, and 'make run-snowflake' reuses"; \
		echo "your snow connection. Fill in only the SOURCE creds you actually load from."; \
	fi

setup: doctor install secrets ## One-command onboarding (doctor + install + secrets)
	@echo ""
	@echo "Setup complete. Next steps:"
	@echo "  make test                 # run the test suite"
	@echo "  make list                 # show pipelines in the registry"
	@echo "  make run-local NAME=pg_public   # load a pipeline locally to DuckDB"

##@ Local verify

test: ## Run the full test suite
	$(UV_RUN) pytest -q

test-config: ## Run the pure config unit tests only (no dlt/network)
	$(UV_RUN) pytest tests/test_registry_config.py -q

lint: ## Lint with ruff
	$(UV_RUN) ruff check .

fmt: ## Format with ruff
	$(UV_RUN) ruff format .

list: ## List pipelines declared in every package's registries/
	DLT_REGISTRY_SOURCE=yaml $(UV_RUN) python -m pipelines.run --list

##@ Docs

# Renders .dlt-update-template/UPDATE-PLAN.md into a self-contained HTML page beside it.
# Pass PLAN=<path/to/file.md> to render a different document; the .html is always
# derived from the input, so the two cannot drift apart.
#
# Runs with --extra docs on top of the default extras rather than instead of them: `uv run`
# syncs the venv to exactly the extras it is given, so passing docs alone would uninstall
# the dev extra on every switch between `make plan` and `make test`.
PLAN ?=
plan: ## Render a plan .md -> self-contained .html (make plan [PLAN=path/to/file.md])
	$(UV) run $(EXTRA_FLAGS) --extra docs python tools/build_plan.py $(PLAN)

##@ CDC (Snowpipe Streaming)
# Continuous change-data-capture peer to the batch runner. Streams source changes
# into Snowflake via the Snowpipe Streaming SDK. Config lives in
# pipelines/cdc/config/registry.yml; see pipelines/cdc/README.md for source + object setup.

cdc-list: ## List CDC pipelines declared in pipelines/cdc/config/registry.yml
	$(UV_RUN_CDC) python -m pipelines.cdc.run_cdc --list

cdc-reset: ## Set a CDC pipeline's capture position to the source head, then exit (make cdc-reset NAME=orders_cdc)
	@if [ -z "$(NAME)" ]; then echo "Set NAME=<cdc pipeline>. See 'make cdc-list'."; exit 2; fi
	$(UV_RUN_CDC) python -m pipelines.cdc.run_cdc $(NAME) --reset

cdc-run: ## Stream a CDC pipeline locally (make cdc-run NAME=orders_cdc [DURATION=0 for forever])
	@if [ -z "$(NAME)" ]; then echo "Set NAME=<cdc pipeline>. See 'make cdc-list'."; exit 2; fi
	$(UV_RUN_CDC) python -m pipelines.cdc.run_cdc $(NAME) --duration $(DURATION)

##@ CDC in Snowflake (SPCS service; live, requires a snow connection)
# A CDC pipeline runs as a LONG-RUNNING service (not a scheduled job). It pays for
# pool nodes while running. Prereqs: image pushed, cdc-spec-upload done, the SECRET
# objects + object DDL from sql/cdc/ applied. See pipelines/cdc/README.md.

cdc-spec-upload: ## Upload the CDC service spec template to @DLT_DB.DEPLOY.SPECS
	@$(call hdr,Upload CDC service spec -> @DLT_DB.DEPLOY.SPECS)
	@$(SNOW) -q "PUT file://deploy/spcs/cdc_service.tmpl.yaml $(SPECS_STAGE) AUTO_COMPRESS=FALSE OVERWRITE=TRUE;" \
	  && printf '\033[0;32m✓ uploaded cdc_service.tmpl.yaml\033[0m\n' \
	  || { printf '\033[0;31m✗ upload failed\033[0m\n'; exit 1; }

cdc-service-up: ## Start a continuous CDC service (NAME= KEY_SECRET= SRC_SECRET= [EAI=] [CDC_POOL=])
	@if [ -z "$(NAME)" ] || [ -z "$(KEY_SECRET)" ] || [ -z "$(SRC_SECRET)" ]; then \
		echo "Set NAME, KEY_SECRET, SRC_SECRET. Example:"; \
		echo "  make cdc-service-up NAME=orders_cdc KEY_SECRET=DLT_DB.OPS.CDC_KEY SRC_SECRET=DLT_DB.OPS.CDC_SRC_PW EAI=cdc_mysql_eai"; \
		exit 2; \
	fi
	@if [ -z "$(EAI)" ]; then echo "WARNING: EAI empty — a CDC source is external, so egress usually needs an EXTERNAL_ACCESS_INTEGRATION."; fi
	@$(call hdr,Start CDC service cdc_$(NAME) in $(CDC_POOL))
	@$(SNOW) -q "DROP SERVICE IF EXISTS DLT_DB.DEPLOY.cdc_$(NAME);" >/dev/null 2>&1 || true
	@$(SNOW) -q "CREATE SERVICE DLT_DB.DEPLOY.cdc_$(NAME) IN COMPUTE POOL $(CDC_POOL) FROM $(SPECS_STAGE) SPECIFICATION_TEMPLATE_FILE='cdc_service.tmpl.yaml' $(if $(EAI),EXTERNAL_ACCESS_INTEGRATIONS = ($(EAI)) ,)MIN_INSTANCES=1 MAX_INSTANCES=1 USING (pipeline => '\"$(NAME)\"', key_secret => '\"$(KEY_SECRET)\"', src_secret => '\"$(SRC_SECRET)\"');" \
	  && printf '\033[0;32m✓ service cdc_$(NAME) created — check: make cdc-service-status NAME=$(NAME)\033[0m\n' \
	  || { printf '\033[0;31m✗ service create failed\033[0m\n'; exit 1; }

cdc-service-status: ## Show a CDC service's status + recent logs (make cdc-service-status NAME=orders_cdc)
	@if [ -z "$(NAME)" ]; then echo "Set NAME=<cdc pipeline>."; exit 2; fi
	@$(call hdr,CDC service cdc_$(NAME) status)
	@$(SNOW_CLI) spcs service status DLT_DB.DEPLOY.cdc_$(NAME) $(SNOW_CLI_CONN) 2>&1 || true
	@$(SNOW_CLI) spcs service logs DLT_DB.DEPLOY.cdc_$(NAME) --container-name cdc --instance-id 0 --num-lines 50 $(SNOW_CLI_CONN) 2>&1 || true

cdc-service-down: ## Stop and drop a CDC service (make cdc-service-down NAME=orders_cdc)
	@if [ -z "$(NAME)" ]; then echo "Set NAME=<cdc pipeline>."; exit 2; fi
	@$(call hdr,Drop CDC service cdc_$(NAME))
	@$(SNOW) -q "DROP SERVICE IF EXISTS DLT_DB.DEPLOY.cdc_$(NAME);" \
	  && printf '\033[0;32m✓ dropped cdc_$(NAME)\033[0m\n' \
	  || { printf '\033[0;31m✗ drop failed\033[0m\n'; exit 1; }

##@ Docs site

docs-install: ## Install docs site dependencies (npm)
	cd $(DOCS_DIR) && npm install

docs-dev: ## Run the docs site locally
	cd $(DOCS_DIR) && npm run dev

docs-build: ## Build the docs site
	cd $(DOCS_DIR) && npm run build

##@ Snowflake artifacts (offline, no connection)

build:
	@mkdir -p build

sync-sql: build ## Emit registry sync SQL -> build/sync.sql
	$(UV_RUN) python -m pipelines.registry_sync --emit-sql --prune > build/sync.sql
	@echo "Wrote build/sync.sql"

tasks-sql: build ## Emit per-pipeline Task DDL -> build/tasks.sql
	$(UV_RUN) python -m deploy.tasks.generate_tasks > build/tasks.sql
	@echo "Wrote build/tasks.sql"

# A SEPARATE FILE, because CREATE OR ALTER TASK resets a Task to SUSPENDED. Applying
# tasks.sql over a running schedule therefore stops it, silently: the DDL succeeds,
# nothing errors, and the next cron fire never happens. Suspended-by-default is the right
# behaviour for a human at a terminal, so the fix is a second file rather than a changed
# default.
tasks-resume-sql: build ## Emit ALTER TASK ... RESUME -> build/resume.sql (apply AFTER tasks.sql)
	$(UV_RUN) python -m deploy.tasks.generate_tasks --resume > build/resume.sql
	@echo "Wrote build/resume.sql"

emit: sync-sql tasks-sql tasks-resume-sql ## Emit sync.sql, tasks.sql and resume.sql

##@ Snowflake setup (live; requires a snow connection)
# Dev is the primary path for developers. Run setup-base once, then setup-dev.
# setup-prod is a separate, customer-tailored flow you run when ready to schedule
# production loads.

setup-base: ## Apply shared control-plane DDL sql/base/* (guard: CONFIRM=1)
	@if [ "$(CONFIRM)" != "1" ]; then \
		echo "Creates roles (DLT_LOADER_ROLE, DLT_DEV_ROLE) + DLT_DB control plane"; \
		echo "(registry table, image repo, spec stage). Re-run with CONFIRM=1"; \
		echo "(optionally SNOW_CONN=<connection>)."; \
		exit 2; \
	fi
	@for f in sql/base/*.sql; do echo "== applying $$f =="; $(SNOW) -f $$f || exit 1; done
	@echo "Base control plane ready. Next (primary): make setup-dev. For scheduled prod later: make setup-prod."

setup-dev: ## Apply development DDL sql/dev/* -- the primary developer path (guard: CONFIRM=1)
	@if [ "$(CONFIRM)" != "1" ]; then \
		echo "Creates DLT_DEV_DB (per-developer schemas), DLT_DEV_POOL, DLT_DEV_WH."; \
		echo "This is where developers work. Re-run with CONFIRM=1  (optionally SNOW_CONN=<connection>)."; \
		exit 2; \
	fi
	@for f in sql/dev/*.sql; do echo "== applying $$f =="; $(SNOW) -f $$f || exit 1; done
	@echo "Dev ready. Grant DLT_DEV_ROLE to developers, then: make dev-spec-upload and make run-spcs."

setup-prod: ## Apply production DDL sql/prod/* -- tailor to the customer's needs first (guard: CONFIRM=1)
	@if [ "$(CONFIRM)" != "1" ]; then \
		echo "Production is a separate, customer-specific flow. Review warehouse sizing,"; \
		echo "multi-cluster, and scheduling in sql/prod/* before applying."; \
		echo "Creates DLT_PROD_DB, DLT_POOL, DLT_WH, and the DLT_LOADER service user."; \
		echo "Re-run with CONFIRM=1. (03b OIDC has placeholders - edit and apply it manually.)"; \
		exit 2; \
	fi
	@for f in sql/prod/01_prod_db.sql sql/prod/02_compute.sql sql/prod/03_service_user.sql; do \
		echo "== applying $$f =="; $(SNOW) -f $$f || exit 1; \
	done
	@echo "Prod ready. Optional: sql/prod/03b_service_user_oidc.sql (set SUBJECT for keyless CI/CD)."

# Observability layer. Applied after setup-prod because ops/08 tags DLT_WH and
# DLT_POOL, and ALTER ... SET TAG has no IF EXISTS form.
#
# THIS TARGET REDIRECTS THE ACCOUNT EVENT TABLE. There is one per account, so
# whatever was reading the previous one goes blind. sql/ops/01_event_table.sql
# carries the check to run first and the statement to reverse it.
setup-ops: ## Apply the observability layer sql/ops/* -- REBINDS THE ACCOUNT EVENT TABLE (guard: CONFIRM=1)
	@if [ "$(CONFIRM)" != "1" ]; then \
		echo "Creates DLT_OPS_WH, the DLT_EVENTS event table, parsed log/metric"; \
		echo "tables fed by streams, the TASK_RUNS / PIPELINE_RUNS run layer, a"; \
		echo "triggered refresh task, retention and cost tags."; \
		echo ""; \
		echo "WARNING: this runs ALTER ACCOUNT SET EVENT_TABLE. An account has ONE,"; \
		echo "so anything already reading it stops receiving telemetry. Check first:"; \
		echo "  SHOW PARAMETERS LIKE 'EVENT_TABLE' IN ACCOUNT;"; \
		echo "See the header of sql/ops/01_event_table.sql before running this."; \
		echo ""; \
		echo "Re-run with CONFIRM=1 (optionally SNOW_CONN=<connection>)."; \
		exit 2; \
	fi
	@for f in sql/ops/*.sql; do echo "== applying $$f =="; $(SNOW) -f $$f || exit 1; done
	@echo "Ops ready. A compute pool with a LIVE node keeps the old event table:"
	@echo "suspend DLT_POOL and DLT_DEV_POOL, then run a pipeline to verify."

# Per-source DDL: two databases, an external access integration and a secret. Applied
# separately from setup-base on purpose, because none of it is shared. See
# sql/sources/README.md.
setup-source: ## Apply one source's DDL sql/sources/$(SOURCE)/* (SOURCE=weather, guard: CONFIRM=1)
	@if [ -z "$(SOURCE)" ]; then echo "Set SOURCE=<name>. See sql/sources/ for what exists."; exit 2; fi
	@if [ ! -d "sql/sources/$(SOURCE)" ]; then \
		echo "No such source: sql/sources/$(SOURCE)"; \
		echo "Scaffold it first:  make new-source NAME=$(SOURCE) HOST=api.example.com"; \
		exit 2; \
	fi
	@if [ "$(CONFIRM)" != "1" ]; then \
		echo "Creates $$(echo $(SOURCE) | tr a-z A-Z)_DEV_DB and _PROD_DB, an external access"; \
		echo "integration, and an API-key secret. 02_external_access.sql needs ACCOUNTADMIN."; \
		echo "Re-run with CONFIRM=1  (optionally SNOW_CONN=<connection>)."; \
		exit 2; \
	fi
	@for f in sql/sources/$(SOURCE)/*.sql; do echo "== applying $$f =="; $(SNOW) -f $$f || exit 1; done
	@echo ""
	@echo "Applied. The secret is still UNSET, and no DDL can set it:"
	@echo "  ALTER SECRET DLT_DB.OPS.$$(echo $(SOURCE) | tr a-z A-Z)_API_KEY SET SECRET_STRING = '<key>';"

new-source: ## Scaffold SQL + registry for a new upstream API (NAME=weather [HOST=api.weather.com])
	@if [ -z "$(NAME)" ]; then echo "Set NAME=<source>, e.g. make new-source NAME=weather HOST=api.weather.com"; exit 2; fi
	$(UV_RUN) python tools/new_source.py $(NAME) $(if $(HOST),--host $(HOST),)

##@ Develop in Snowflake

dev-spec-upload: ## Upload the dev job spec templates (with- and no-secret) to @DLT_DB.DEPLOY.SPECS
	@$(call hdr,Upload dev spec templates -> @DLT_DB.DEPLOY.SPECS)
	@mkdir -p build
	@$(SNOW_LOADER) -q "PUT file://deploy/spcs/dlt_dev_job.tmpl.yaml $(SPECS_STAGE) AUTO_COMPRESS=FALSE OVERWRITE=TRUE;" > build/spec.out 2>&1 \
	  && $(SNOW_LOADER) -q "PUT file://deploy/spcs/dlt_dev_job_nosecret.tmpl.yaml $(SPECS_STAGE) AUTO_COMPRESS=FALSE OVERWRITE=TRUE;" >> build/spec.out 2>&1 \
	  && printf '\033[0;32m✓ uploaded dlt_dev_job.tmpl.yaml + dlt_dev_job_nosecret.tmpl.yaml\033[0m\n' \
	  || { printf '\033[0;31m✗ upload failed\033[0m\n'; cat build/spec.out; exit 1; }

snow-env: ## Print export lines for a snow connection, e.g. eval "$(make snow-env CONN=innovation-igloo)"
	@$(UV_RUN) python -m deploy.snow_env $(CONN)

dev-pool-status: ## Show DLT_DEV_POOL state (must be ACTIVE/IDLE before run-spcs)
	@$(call hdr,DLT_DEV_POOL status)
	@$(SNOW) --format json -q "DESCRIBE COMPUTE POOL DLT_DEV_POOL" 2>/dev/null \
	  | python3 -c 'import sys,json; d=json.load(sys.stdin); r=d[0] if isinstance(d,list) else d; print("  state:", r.get("state"), " nodes: active="+str(r.get("active_nodes")), "idle="+str(r.get("idle_nodes")), "min="+str(r.get("min_nodes")), "max="+str(r.get("max_nodes")))' \
	  || echo "  (could not read pool state)"

##@ SPCS image

image-build: ## Build the SPCS image (linux/amd64; Docker required)
	@echo "Building linux/amd64 (required by SPCS x86_64 pools)."
	@echo "On Apple Silicon this emulates via QEMU and is slow -- prefer the CI"
	@echo "image build (.github/workflows/deploy.yml) on an amd64 runner."
	docker build --platform linux/amd64 --load -f deploy/spcs/Dockerfile -t $(IMAGE) .

image-login: ## Docker-login to the Snowflake image registry via snow
	$(SNOW_CLI) spcs image-registry login $(SNOW_CLI_CONN)

image-push: image-build image-login ## Build + push the image to DLT_DB.DEPLOY.IMAGES
	@host="$$($(SNOW_CLI) spcs image-registry url $(SNOW_CLI_CONN))"; \
	  target="$$host$(IMAGE_REPO)/$(IMAGE)"; \
	  echo "Pushing to $$target"; \
	  docker tag $(IMAGE) "$$target" && docker push "$$target"

##@ Run a pipeline
# THREE TARGETS, NAMED BY WHERE THE WORK HAPPENS AND WHERE THE DATA LANDS. They are kept
# adjacent on purpose: the difference between them is the whole mental model of this repo, and
# it is easier to see when they sit together.
#
#   run-local       laptop     -> DuckDB          no credentials, no Snowflake
#   run-snowflake   laptop     -> Snowflake       your snow connection, dev schema
#   run-spcs        container  -> Snowflake       in-Snowflake, secret from a SECRET object
#
# All three take the same NAME=/GROUP=/RESOURCE=/PARAM= selection flags.

run-local: ## laptop -> DuckDB, no credentials (NAME=|GROUP= [RESOURCE="a b"] [PARAM="k=v"] [DEST=])
	@if [ -z "$(NAME)$(GROUP)" ]; then \
		echo "Set NAME=<pipeline> or GROUP=<group>. See 'make list'."; \
		exit 2; \
	fi
	@mkdir -p $(dir $(DUCKDB_PATH))
	DLT_REGISTRY_SOURCE=yaml DLT_DESTINATION=$(DEST) \
	  DESTINATION__DUCKDB__CREDENTIALS=$(DUCKDB_PATH) \
	  $(UV_RUN) python -m pipelines.run $(if $(GROUP),--group $(GROUP),$(NAME)) $(RES_FLAGS) $(PARAM_FLAGS)

run-snowflake: ## laptop -> Snowflake via a snow connection (NAME= [RESOURCE=] [PARAM=] [CONN=] [DATASET=] [SF_DATABASE=])
	@if [ -z "$(NAME)" ]; then echo "Set NAME=<pipeline>. See 'make list'."; exit 2; fi
	@$(call hdr,Run '$(NAME)' from this laptop -> Snowflake)
	@$(snow_env_or_die); \
	  ds="$(DATASET)"; ds="$${ds:-$$DLT_DEV_DATASET}"; \
	  if [ -n "$(SF_DATABASE)" ]; then db="$(SF_DATABASE)"; else \
	    $(call resolve_db_or_die,$(NAME),DEV); \
	  fi; \
	  printf '  \033[2mpipeline=%s database=%s dataset=%s role=%s\033[0m\n' "$(NAME)" "$$db" "$$ds" "$(DEV_ROLE)"; \
	  DLT_REGISTRY_SOURCE=yaml DLT_DESTINATION=snowflake \
	  DESTINATION__SNOWFLAKE__CREDENTIALS__ROLE=$(DEV_ROLE) SNOWFLAKE_ROLE=$(DEV_ROLE) \
	  DESTINATION__SNOWFLAKE__CREDENTIALS__WAREHOUSE=$(DEV_WH) SNOWFLAKE_WAREHOUSE=$(DEV_WH) \
	  DESTINATION__SNOWFLAKE__CREDENTIALS__DATABASE="$$db" DLT_DATASET="$$ds" \
	  $(UV_RUN) python -m pipelines.run $(NAME) $(RES_FLAGS) $(PARAM_FLAGS) \
	    && printf '\033[0;32m✓ ran %s -> %s.%s as %s\033[0m\n' "$(NAME)" "$$db" "$$ds" "$(DEV_ROLE)" \
	    || { printf '\033[0;31m✗ run failed\033[0m\n'; exit 1; }

# SECRET / ENVVAR / EAI are read FROM THE REGISTRY when the pipeline declares them, so a dev
# run needs the same one argument a scheduled Task does. Pass them explicitly only to override.
run-spcs: ## Snowflake container -> Snowflake dev schema (NAME= [DATASET=]; secret/EAI come from the registry)
	@if [ -z "$(NAME)" ]; then echo "Set NAME=<pipeline>. See 'make list'."; exit 2; fi
	@if [ -n "$(SECRET)" ] && [ -z "$(ENVVAR)" ]; then \
		echo "SECRET set but ENVVAR missing. Provide both, or omit both and let the"; \
		echo "registry supply them:  make run-spcs NAME=$(NAME)"; \
		exit 2; \
	fi
	@$(call hdr,Dev run '$(NAME)' in SPCS)
	@$(snow_env_or_die); \
	  ds="$(DATASET)"; ds="$${ds:-$$DLT_DEV_DATASET}"; \
	  secret="$(SECRET)"; envvar="$(ENVVAR)"; eai="$(EAI)"; \
	  if [ -z "$$secret" ]; then \
	    secret="$$(DLT_REGISTRY_SOURCE=yaml $(UV_RUN) python -m pipelines.common.models --secret $(NAME) 2>/dev/null || true)"; \
	    envvar="$$(DLT_REGISTRY_SOURCE=yaml $(UV_RUN) python -m pipelines.common.models --env-var $(NAME) 2>/dev/null || true)"; \
	  fi; \
	  if [ -z "$$eai" ]; then \
	    eai="$$(DLT_REGISTRY_SOURCE=yaml $(UV_RUN) python -m pipelines.common.models --external-access $(NAME) 2>/dev/null || true)"; \
	  fi; \
	  if [ -n "$$secret" ] && [ -n "$$envvar" ]; then \
	    tmpl='dlt_dev_job.tmpl.yaml'; \
	    using="USING (pipeline => '\"$(NAME)\"', dataset => '\"$$ds\"', secret => '\"$$secret\"', env_var => '\"$$envvar\"')"; \
	  else \
	    tmpl='dlt_dev_job_nosecret.tmpl.yaml'; \
	    using="USING (pipeline => '\"$(NAME)\"', dataset => '\"$$ds\"')"; \
	  fi; \
	  printf '  \033[2mpipeline=%s dataset=%s template=%s eai=%s\033[0m\n' "$(NAME)" "$$ds" "$$tmpl" "$${eai:-none}"; \
	  $(SNOW_DEV) -q "DROP SERVICE IF EXISTS DLT_DB.DEPLOY.dlt_dev_$(NAME);" >/dev/null 2>&1 || true; \
	  $(SNOW_DEV) -q "EXECUTE JOB SERVICE IN COMPUTE POOL DLT_DEV_POOL NAME = DLT_DB.DEPLOY.dlt_dev_$(NAME) $${eai:+EXTERNAL_ACCESS_INTEGRATIONS = ($$eai) }FROM $(SPECS_STAGE) SPECIFICATION_TEMPLATE_FILE='$$tmpl' $$using;" \
	    && printf '\033[0;32m✓ dev run complete -> %s\033[0m\n' "$$ds" \
	    || { printf '\033[0;31m✗ dev run failed\033[0m\n'; exit 1; }

##@ Snowflake apply (live; requires a snow connection)

sync-apply: sync-sql ## Apply build/sync.sql to the account (as DLT_LOADER_ROLE)
	@$(call hdr,Sync registry -> DLT_DB.OPS.PIPELINE_REGISTRY)
	@$(SNOW_LOADER) -f build/sync.sql > build/sync.out 2>&1 \
	  && printf '\033[0;32m✓ synced %s pipeline(s)\033[0m \033[2m(full log: build/sync.out)\033[0m\n' "$$(grep -c 'MERGE INTO' build/sync.sql)" \
	  || { printf '\033[0;31m✗ sync failed\033[0m\n'; cat build/sync.out; exit 1; }

tasks-apply: tasks-sql ## Apply build/tasks.sql as DLT_LOADER_ROLE (Tasks left SUSPENDED)
	@$(call hdr,Apply per-pipeline Tasks)
	@$(SNOW_LOADER) -f build/tasks.sql > build/tasks.out 2>&1 \
	  && printf '\033[0;32m✓ applied %s task(s)\033[0m \033[2m(full log: build/tasks.out)\033[0m\n' "$$(grep -c 'CREATE OR ALTER TASK' build/tasks.sql)" \
	  || { printf '\033[0;31m✗ tasks apply failed\033[0m\n'; cat build/tasks.out; exit 1; }
	@echo "Tasks are SUSPENDED. Start them with: make tasks-resume"

# Deliberately NOT part of tasks-apply. Generating a schedule and starting a schedule are
# different decisions, and a template should not begin consuming credits on a deploy.
# CI is the exception and runs both in sequence, because it re-applies on every registry
# change and would otherwise stop every schedule it touches.
tasks-resume: tasks-resume-sql ## Resume every scheduled Task (starts consuming credits)
	@$(call hdr,Resume scheduled Tasks)
	@$(SNOW_LOADER) -f build/resume.sql > build/resume.out 2>&1 \
	  && printf '\033[0;32m✓ resumed %s task(s)\033[0m\n' "$$(grep -c '^ALTER TASK' build/resume.sql)" \
	  || { printf '\033[0;31m✗ resume failed\033[0m\n'; cat build/resume.out; exit 1; }

deploy: sync-apply tasks-apply ## Sync registry + apply Tasks (Tasks created SUSPENDED)
	@echo ""
	@echo "Deployed, and NOTHING IS SCHEDULED YET. Tasks are created SUSPENDED by design:"
	@echo "generating a schedule and starting one are different decisions. Start them with:"
	@echo "    make tasks-resume"

##@ Cleanup

clean: ## Remove .venv, build artifacts, caches, and local DuckDB files
	rm -rf .venv build .pytest_cache
	find . -type d -name __pycache__ -prune -exec rm -rf {} +
	# Both: duck-db/ is the current location, *.duckdb catches files left by an older
	# checkout. Nothing here is precious; a local run regenerates it.
	rm -rf duck-db
	rm -f *.duckdb

clean-docs: ## Remove the docs site node_modules
	rm -rf $(DOCS_DIR)/node_modules
