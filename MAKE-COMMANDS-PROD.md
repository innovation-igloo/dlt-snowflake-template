# Running pipelines in production

The third of three runbooks. Read [MAKE-COMMANDS.md](MAKE-COMMANDS.md) for the flags and
[MAKE-COMMANDS-SPCS.md](MAKE-COMMANDS-SPCS.md) for the container before this one.

Everything here happens when nobody is watching. That is the only real difference, and it is the
reason for most of the design.

---

## What a Task can and cannot do

A Task passes **no arguments**. There is no `--resource`, no `--param`, no date on a command line.
That single constraint explains the rest:

| Need | How a manual run does it | How a Task does it |
|---|---|---|
| A moving date window | `PARAM="since=2026-08-05"` | a `{yesterday}` token in the registry, resolved at run time |
| The credential | `SECRET=` on the command line, or the registry | `secret` field in the registry, mounted by the job spec |
| Network egress | `EAI=` on the command line, or the registry | `external_access` field, emitted into the Task DDL |
| Which database | resolved from the registry | resolved from the registry, always the `_PROD_DB` |

So a scheduled pipeline must carry `schedule`, `secret`, `env_var` and `external_access` in its
registry entry. **Validation fails if one is missing**, because the alternative is finding out at
09:00 UTC with nobody at a terminal.

Neither shipped pipeline sets `schedule`, so the template creates no Task until you add one. This
is the shape a scheduled entry takes (`my_api` is the placeholder section in
`.dlt/secrets.toml.example`; substitute your own source):

```yaml
- name: my_api
  schedule: "*/30 * * * *"
  secret: DLT_DB.OPS.MY_API_TOKEN
  env_var: SOURCES__MY_API__TOKEN
  external_access: MY_API_EAI
```

Cron is five fields and **Sunday is 0**. Stagger the hours if several pipelines share a compute
pool with a low `MAX_NODES`. A fixed UTC cron drifts by an hour against local time when the clocks
change, which matters if a schedule is meant to line up with a source's own daily cutoff.

---

## Deploying

```bash
make sync-apply          # registries/*.yml -> DLT_DB.OPS.PIPELINE_REGISTRY
make tasks-sql           # generate build/tasks.sql
make tasks-apply         # apply it; Tasks are created SUSPENDED
make tasks-resume        # start them (this begins consuming credits)
```

`make deploy` does the sync and the apply in one step once you trust it. It deliberately does
**not** resume.

**Read `build/tasks.sql` before applying it the first time.** The job spec is rendered locally and
inlined into each Task, so that file is the complete, literal statement of what will run every
night — image, env, secret binding and all. Nothing is resolved later.

**Tasks are created suspended, and that is not an oversight.** Generating a schedule and starting
one are different decisions, and a template should not begin consuming credits because somebody ran
a deploy. CI is the one exception: it runs both in sequence, because `CREATE OR ALTER TASK` resets a
Task to suspended and a deploy that skipped the resume would silently stop every schedule it
touched.

**These targets run as `DLT_LOADER_ROLE`, not your default role.** A Task runs with the privileges
of its **owner**, so one created by `SYSADMIN` works fine while granting every scheduled load far
more than it needs — and fixing it later is a `GRANT OWNERSHIP` per Task rather than a re-run.
`make tasks-apply` uses `$(SNOW_LOADER)` to get this right. A Task applied by hand without `--role`
will not be.

### Why the spec is inlined rather than staged

`SPECIFICATION_TEMPLATE_FILE` looks tidier and does not work here. Every Task fails a couple of
seconds after firing with:

```
Unable to render service spec from given template:
Object 'snowflake.snowpark.pypi_shared_repository' does not exist or not authorized
```

Snowflake's server-side renderer resolves a dependency outside your control. Rendering locally
removes the whole class of problem and makes the emitted SQL self-describing.

The cost: changing the image reference or the container env means re-running `make tasks-apply`
rather than re-uploading one file. The dev job templates **are** staged, which is why
`make dev-spec-upload` exists and has no production equivalent.

---

## Starting and stopping

```sql
SHOW TASKS IN SCHEMA DLT_DB.OPS;    -- `state` is started | suspended
                                    -- `owner` must read DLT_LOADER_ROLE
```

```bash
snow sql --role DLT_LOADER_ROLE -q "ALTER TASK DLT_DB.OPS.dlt_task_my_api SUSPEND;"
```

**Resume one at a time, cheapest first**, confirming each before the next. Run one by hand without
waiting for its cron:

```sql
EXECUTE TASK DLT_DB.OPS.dlt_task_my_api;
```

That works on a **suspended** Task, which makes it the right way to test before resuming anything.

---

## Watching it

Three layers, and they fail differently.

```sql
-- 1. Did the Task fire, and did the SQL succeed?
SELECT name, state, scheduled_time, completed_time, error_code, error_message
FROM TABLE(DLT_DB.INFORMATION_SCHEMA.TASK_HISTORY(
    SCHEDULED_TIME_RANGE_START => DATEADD(day, -2, CURRENT_TIMESTAMP())))
ORDER BY scheduled_time DESC;

-- 2. Did the pipeline inside it load anything?
SELECT pipeline, status, row_counts::string AS counts, error, finished_at
FROM DLT_PROD_DB.OPS._DLT_RUNS
WHERE finished_at > DATEADD(day, -2, CURRENT_TIMESTAMP())
ORDER BY finished_at DESC;

-- 3. Why did the container fail? Job services are auto-named, so find it first.
SHOW SERVICES IN SCHEMA DLT_DB.OPS;
--   the `comment` column carries the pipeline name; take the newest matching `name`
SELECT SYSTEM$GET_SERVICE_LOGS('DLT_DB.OPS.<service name>', 0, 'dlt');
```

**A green Task is not a successful load.** `TASK_HISTORY` reports whether `EXECUTE JOB SERVICE`
returned, and a job that runs and loads zero rows returns fine. `_DLT_RUNS` is the one that knows
what was written. Check layer 2, not layer 1.

**A missing `_DLT_RUNS` row is worse than a failed one.** It means the container died before the
observability write, so go to layer 3.

**Job services have generated names on purpose.** The Task DDL sets `COMMENT` but no `NAME`. A
completed job service is retained for 30 days so its logs stay readable, and there is no
`OR REPLACE`, so a fixed name would succeed exactly once and then collide every night for a month.
Letting Snowflake name each run keeps the history instead of destroying the previous night's logs;
`COMMENT` is what keeps `SHOW SERVICES` readable.

### Failure table

| Symptom | Cause | Fix |
|---|---|---|
| Task never fires | still suspended, or a deploy reset it | `SHOW TASKS`; `ALTER TASK ... RESUME` |
| `Object 'DLT_DB...JOB_...' already exists` | a fixed job-service `NAME` was added | remove it; a completed job lingers 30 days |
| `Insufficient privileges to operate on schema 'OPS'` | auto-named services are created in the Task's own schema | `GRANT CREATE SERVICE ON SCHEMA DLT_DB.OPS TO ROLE DLT_LOADER_ROLE` |
| `syntax error ... unexpected 'EXTERNAL_ACCESS_INTEGRATIONS'` | clause after `FROM` | it belongs **before** `FROM` |
| `SECRET ... does not exist or not authorized` | missing `READ` on the secret | `GRANT READ ON SECRET ... TO ROLE DLT_LOADER_ROLE` |
| `KeyError` from `dlt.secrets` | `env_var` does not match the registry `secret:` path | fix the registry, re-sync, re-apply |
| connection timeout to the source | EAI missing from the Task | check `external_access` is set, re-generate, re-apply |
| cannot create the target schema | no `CREATE SCHEMA` grant on the prod database | `sql/sources/<name>/01_databases.sql` |
| runs fine, loads a stale window | a token did not resolve | check the log line `resolved runtime tokens` |
| `no enabled pipeline named ...` | registry table out of date | `make sync-apply` |
| every schedule stopped after a deploy | `CREATE OR ALTER TASK` resets to suspended | `make tasks-resume`; in CI, keep the resume step |

**Everything above is safe to re-run.** Keyed merges mean a repaired Task run repeats work rather
than duplicating rows.

---

## Backfilling in production

There is no Make target for this, deliberately. The dev role has no write grant on the prod
database and the prod role has no read grant on dev, so a backfill target would mean widening one
of them — which gives a laptop a standing route into production data. `SYSADMIN` spans both, so a
one-off backfill is an explicit, audited act by somebody who already holds it.

If you seed a prod schema from a dev one, transfer ownership afterwards:

```sql
USE ROLE SYSADMIN;

-- Without these the first Task fails on a permission error that reads nothing like
-- an ownership problem.
GRANT OWNERSHIP ON SCHEMA DLT_PROD_DB.RAW
    TO ROLE DLT_LOADER_ROLE COPY CURRENT GRANTS;
GRANT OWNERSHIP ON ALL TABLES IN SCHEMA DLT_PROD_DB.RAW
    TO ROLE DLT_LOADER_ROLE COPY CURRENT GRANTS;
```

```sql
SHOW SCHEMAS LIKE 'RAW' IN DATABASE DLT_PROD_DB;   -- owner must read DLT_LOADER_ROLE
```

Cloning rather than reloading is usually right: it is instant, costs no storage and makes no
requests to the source, and it carries dlt's `_dlt_*` state so the first Task **continues** rather
than rebuilding from scratch.

---

## One thing a backfill cannot fix

For a resource written with `scd2`, the schedule is not a convenience. A state that was never
captured while it was true cannot be recovered by any later backfill, because the source only ever
reports what is true now. If history matters for a resource, the cadence has to be right before it
starts, not after.
