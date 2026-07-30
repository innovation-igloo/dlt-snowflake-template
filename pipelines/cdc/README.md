# CDC + Snowpipe Streaming (`pipelines/cdc`)

A code-first **change-data-capture** path that streams source changes into Snowflake
with sub-minute latency via the **Snowpipe Streaming SDK** (High-Performance
Architecture) — no Apache NiFi / Openflow Control Plane. It is the continuous peer
to the batch dlt runner: same repo, same image, same Makefile / deploy /
observability, but its own registry and execution model.

> **Verified:** MySQL / Amazon RDS (binlog). The `postgres_wal`, `sqlserver_cdc`, and
> `generic_incremental` adapters ship as **unverified reference templates** and are
> rejected by config validation until adapted — see [`references/sources.md`](references/sources.md).

## How it fits the template

| | Batch (`pipelines/batch/run.py`) | CDC (`pipelines/cdc/run_cdc.py`) |
|---|---|---|
| Config | `pipelines/batch/registry.yml` (`PipelineSpec`) | `pipelines/cdc/config/registry.yml` (`CDCSpec`) |
| Write path | dlt Snowflake destination | Snowpipe Streaming SDK -> landing table |
| Execution | SPCS **job** fired by a cron **Task** | long-running SPCS **service** |
| Auth | ambient OAuth session token | RSA **key-pair** (SDK requirement) |
| Freshness | schedule interval | seconds (streaming) + Dynamic Table lag |

## The change-record contract

Every adapter emits the same record shape, so the writer + Dynamic Table are
source-agnostic:

```
{ <business columns...>,
  "_cdc_op":     "I" | "U" | "D",       # insert / update / delete
  "_deleted":    true | false,           # true on delete events
  "_cdc_seq":    <monotonic int>,        # ordering key (latest wins)
  "_cdc_read_at":"YYYY-MM-DD HH:MM:SS" } # UTC capture time
```

```
capture adapter -> streaming_writer (Snowpipe Streaming) -> landing table (append-only)
                -> Dynamic Table (dedup by PK on _cdc_seq desc, drop _deleted) -> current-state table
```

## Local development

```bash
make cdc-list                       # list CDC pipelines in pipelines/cdc/config/registry.yml
export SOURCE_PASSWORD=...           # source DB password (referenced as ${SOURCE_PASSWORD})
make cdc-reset NAME=orders_cdc       # set capture position to the source head, then exit
make cdc-run   NAME=orders_cdc DURATION=0   # stream continuously (Ctrl-C to stop)
```

Locally the writer reads the private key from `snowflake.private_key_path` and the
capture position from a local JSON file (`source.checkpoint_file`).

## Configure a pipeline

Add an entry to [`registry.yml`](registry.yml). Secrets are **never** inline — use
`${ENV_VAR}` references (expanded from the shell locally, from mounted secrets in
SPCS). Validation enforces MySQL-only, required keys, and that the pipe name does
not end in the reserved `-streaming` suffix.

## Snowflake objects

1. Account setup (run once, fill in placeholders) — [`sql/cdc/`](../../sql/cdc):
   - `01_checkpoints.sql` — `DLT_DB.OPS.CDC_CHECKPOINTS` durable position table.
   - `02_service_user.sql` — `CDC_LOADER` (`TYPE=SERVICE`) + `CDC_ROLE` + key-pair + `CREATE PIPE` grant.
   - `03_secrets.sql` — SECRETs holding the private key + source password (SPCS only).
   - `04_external_access.sql` — network rule + External Access Integration for source egress (SPCS only).
2. Per-table objects — fill in and run the templates in
   [`sql/cdc/object_templates/`](../../sql/cdc/object_templates): `landing_table.sql`,
   `streaming_pipe.sql`, `dynamic_table.sql`. Create them **as the schema-owning
   role** so the pipe can be created. The pipe name must **not** end in `-STREAMING`.

## Run continuously in Snowflake (SPCS service)

A CDC pipeline runs as a **long-running service** (it pays for pool nodes while
running — size accordingly and drop it when idle).

```bash
make image-push                      # build + push the shared image (includes the cdc extra)
make cdc-spec-upload                 # upload deploy/spcs/cdc_service.tmpl.yaml to @DLT_DB.DEPLOY.SPECS
make cdc-service-up NAME=orders_cdc \
  KEY_SECRET=DLT_DB.OPS.CDC_KEY \
  SRC_SECRET=DLT_DB.OPS.CDC_SRC_PW \
  EAI=CDC_MYSQL_EAI                   # egress to the source DB
make cdc-service-status NAME=orders_cdc
make cdc-service-down   NAME=orders_cdc
```

In SPCS the service mounts the two secrets as env vars (`CDC_PRIVATE_KEY`,
`SOURCE_PASSWORD`) and checkpoints to `DLT_DB.OPS.CDC_CHECKPOINTS` so a container
restart resumes exactly. Set `snowflake.private_key_env: CDC_PRIVATE_KEY` in the
registry entry for the SPCS path.

## Verify

```sql
SELECT COUNT(*) FROM <db>.<schema>.<landing_table>;                 -- events landing (~seconds)
SELECT * FROM <db>.<schema>.<current_table> WHERE <pk> = <known>;   -- merged current state (+ DT lag)
```

Insert/update/delete a row at the source and confirm it appears (and deletes
disappear from the current-state table).

## Tuning

Latency ~= `commit(~2.5s) + flush_interval/2`. Lower `streaming.flush_interval_s`
(-> 1s) for lower latency; raise it for larger, more efficient batches. Lower the
Dynamic Table `target_lag` if the merged table (not just landing) must be fresher.
See [`references/tuning.md`](references/tuning.md) for the measured model and the
honest comparison to Openflow.

## Troubleshooting

- **`get_pipe_info ... 404 ERR_TABLE_DOES_NOT_EXIST_NOT_AUTHORIZED`** — pipe missing
  or wrong role. Create the pipe as the schema-owning role; confirm `snowflake.pipe`
  matches exactly.
- **`Pipe name cannot end with reserved suffix -STREAMING`** — rename the pipe (e.g.
  `<TABLE>_CDC_PIPE`). Config validation catches this before you deploy.
- **`Authentication ... rejected by authentication policy`** — use the `TYPE=SERVICE`
  key-pair user, not a person user (MFA policy blocks person key-pair).
- **Service can't reach the source** — attach the External Access Integration:
  `make cdc-service-up ... EAI=<name>` (see `sql/cdc/04_external_access.sql`).
- **Position lost after a restart in SPCS** — confirm `DLT_DB.OPS.CDC_CHECKPOINTS`
  exists and the service role has DML on it (`sql/cdc/01_checkpoints.sql`).
