# Running pipelines from your laptop

The first of three runbooks, split by where the work actually happens:

| File | Runner | Make target |
|---|---|---|
| **this file** | your laptop | `run-local`, `run-snowflake` |
| [MAKE-COMMANDS-SPCS.md](MAKE-COMMANDS-SPCS.md) | a Snowflake container, by hand | `run-spcs` |
| [MAKE-COMMANDS-PROD.md](MAKE-COMMANDS-PROD.md) | a scheduled Snowflake Task | `deploy`, `tasks-resume` |

Read this one first. The other two cover only what is different when somebody else is holding
the keyboard.

`make help` lists every target. This file is about the handful you will actually type.

---

## The two local targets

```bash
make run-local     NAME=sample   # -> DuckDB, no credentials, no Snowflake
make run-snowflake NAME=sample   # -> Snowflake, via your `snow` connection
```

They run **the same code against the same registry**. The only difference is the destination,
which is why `run-local` is the right place to try a registry change: same command shape, no
credentials, nothing written to Snowflake.

```bash
make list                        # every pipeline, with its source and schedule
make test                        # full suite, offline
```

**`run-local` needs no secrets for `sample`.** It is an in-code generator, so a fresh clone can
load something before any Snowflake object exists. Real sources still need their credential in
`.dlt/secrets.toml`.

---

## You never type the database

The registry holds a **stem**, not a database name:

```yaml
database: DLT          # -> DLT_DEV_DB in dev, DLT_PROD_DB in prod
```

The target resolves it and prints the answer before it loads anything. To see where a pipeline
would go without running it:

```bash
python -m pipelines.common.models --database sample --env DEV    # -> DLT_DEV_DB
python -m pipelines.common.models --database sample --env PROD   # -> DLT_PROD_DB
```

**There is deliberately no per-run database override in the normal path.** `SF_DATABASE=` exists
as an escape hatch, but a stale `export SF_DATABASE=...` left over from one source is exactly how
another source's data lands in the wrong place with nothing to notice it. Change the registry
entry instead.

Your dev schema is derived from your Snowflake user, so two developers never collide:

```bash
make snow-env                    # prints the exports, including DLT_DEV_DATASET=DEV_<user>
```

### Which schema a run lands in

This catches everyone once, because the schema is **not** the same across the three targets:

| Target | Database | Schema | Set by |
|---|---|---|---|
| `run-local` | the DuckDB file | the registry's `dataset_name` | `dataset_name: RAW_SAMPLE` |
| `run-snowflake` | `DLT_DEV_DB` | `DEV_<your user>` | `DLT_DATASET`, from your `snow` connection |
| `run-spcs` | `DLT_DEV_DB` | `DEV_<your user>` | passed in the job spec |
| a Task | `DLT_PROD_DB` | the registry's `dataset_name` | `DLT_DATASET` is unset in prod |

`DLT_DATASET` overrides `dataset_name` for one run. Dev targets set it so that concurrent work
isolates itself; production leaves it unset, so the registry decides. `DATASET=` on the command
line overrides it again if you want a scratch schema.

The run prints the resolved answer before it loads anything:

```
starting pipeline (source=sample, destination=snowflake, dataset=DEV_TGORDONJR, ...)
```

---

## Selecting less than everything

Three flags, and they compose:

```bash
make run-local NAME=pg_public RESOURCE="customers orders"
make run-local GROUP=batch_hourly

# Query-param overrides apply to an API source, so `my_api` here stands for a
# rest_api pipeline you add; neither shipped pipeline takes query params.
make run-local NAME=my_api PARAM="state=open"
```

| Flag | Selects | Notes |
|---|---|---|
| `NAME=` | one pipeline | required unless `GROUP=` is set |
| `GROUP=` | every pipeline in a group | `run-local` and `run-snowflake` only |
| `RESOURCE=` | a subset of that pipeline's resources | space-separated, quoted |
| `PARAM=` | query-param overrides | `k=v`, or `resource:k=v` |

**A bare `PARAM` binds to the selected resource.** That is unambiguous only while a pipeline has
exactly one resource. Add the `resource:` prefix as soon as it has more than one, because
the runner refuses to guess:

```bash
make run-local NAME=my_api RESOURCE=orders PARAM="orders:since=2026-01-01"
```

**For a parent-child pipeline the filter belongs on the PARENT.** If one resource lists items and a
second fetches one request per item, a filter on the child does nothing: by then each request is
already about one specific item, and the parent has already listed everything the source holds. That
turns a few hundred requests into several thousand and still loads the wrong scope.

```bash
# Wrong: `line_items` is the child, so this filters nothing and fans out over everything.
make run-local NAME=my_api PARAM="line_items:since=2026-01-01"

# Right: filter the resource that lists the parents.
make run-local NAME=my_api PARAM="orders:since=2026-01-01"
```

---

## Runtime tokens

A registry value can carry a token that resolves when the pipeline runs, rather than a literal
that goes stale:

| Token | Resolves to |
|---|---|
| `{today}` | `YYYY-MM-DD`, today, UTC |
| `{yesterday}` | `YYYY-MM-DD`, yesterday, UTC |
| `{current_year}` | `YYYY` |
| `{current_month}` | `MM` |

```yaml
params:
  since: "{yesterday}"
```

Only an **exact** match is substituted, so `since_{today}` is left alone.

These are for a source with no usable cursor. Where one exists, prefer dlt's own incremental
loading: a rest_api entry can reference `{incremental.start_value}`, which dlt resolves from the
last loaded cursor value (an `updated_at`, say) rather than by the token substitution above.

**A `--param` still wins.** Overrides merge after the token resolves, so nothing about scheduling
changes how you load history.

**Why not a literal date.** It works until the day nobody remembers it. Then every run reports
success while re-fetching the same window forever. The resolved value is logged for exactly this
reason:

```
resolved runtime tokens: {'today': '2026-08-06', 'yesterday': '2026-08-05', ...}
```

A wrong resolved value is invisible afterwards. The run succeeds, the row counts look ordinary,
and only a query over the loaded data would show it.

---

## Checking a load

`_DLT_RUNS` lives in the **destination** database, next to the data it describes:

```sql
-- What ran, with what selection, and what it wrote.
SELECT pipeline, status, resources, params, row_counts::string AS counts, finished_at
FROM DLT_DEV_DB.OPS._DLT_RUNS
ORDER BY finished_at DESC LIMIT 20;
```

The column is `finished_at`. There is no `started_at`.

**`resources` and `params` are NULL for a whole-pipeline run and populated for a filtered one**,
so a partial load cannot masquerade as a complete one afterwards.

Then the shape of the data itself. `sample` merges both of its resources on `id`, so:

```sql
-- Substitute your own schema: RAW_SAMPLE after run-local, DEV_<user> after
-- run-snowflake. See "Which schema a run lands in" above.
--
-- In every merge table, COUNT(*) must equal the distinct count of the merge key.
-- If it does not, the merge key is wrong and rows accumulate on every run.
SELECT COUNT(*) AS n, COUNT(DISTINCT id) AS ids
FROM DLT_DEV_DB.DEV_TGORDONJR.ORDERS;

-- Did the filter actually bite? Must return only what you asked for. Group by
-- whatever column the parameter was supposed to narrow.
SELECT status, COUNT(*) FROM DLT_DEV_DB.DEV_TGORDONJR.ORDERS GROUP BY 1;
```

### Coverage: is every parent represented?

Only relevant once a pipeline fans out — one resource lists parents and another fetches per-parent
detail. It is the single most useful check for that shape, and the only one that catches a whole
parent silently going missing. A fan-out that skips items produces no error, no warning and a green
run, and nothing inside the child table reveals it. You have to join back and count.

```sql
-- Substitute your own parent/child tables and the child's foreign key. dlt names a
-- nested reference `<parent>__<field>`, so a child of `orders` keyed on the parent's
-- `id` arrives as `order__id`.
WITH p AS (SELECT id FROM DLT_DEV_DB.RAW_MY_API.ORDERS)
SELECT COUNT(*) AS parents,
       COUNT(*) - COUNT(DISTINCT CASE WHEN c.order__id IS NOT NULL THEN p.id END)
         AS missing_children
FROM p
LEFT JOIN (SELECT DISTINCT order__id FROM DLT_DEV_DB.RAW_MY_API.LINE_ITEMS) c
  ON p.id = c.order__id;
```

**A non-zero result is not automatically a bug.** Before re-running anything, list the specific
parents and ask the source directly. Zero rows from the source means it does not have them and
re-running will not help; rows from the source mean the load genuinely missed them.

### Tables that only accumulate

For a resource written with `scd2`, **current rows are `WHERE _dlt_valid_to IS NULL`**. Other
tables need no such filter, so it is easy to forget, and forgetting it silently returns every
historical version instead of erroring.

---

## When something fails

**Re-run it.** Every resource configured to merge is keyed, so a partial load is repaired by
repeating the command. There is no cleanup step and no risk of duplication.

**Check `_DLT_RUNS` for the failure**, which is recorded with its resources and params even when
the run never moved a row:

```sql
SELECT pipeline, resources, params, error, finished_at
FROM DLT_DEV_DB.OPS._DLT_RUNS WHERE status = 'failed' ORDER BY finished_at DESC;
```

| Symptom | Cause | Fix |
|---|---|---|
| `ConfigFieldMissingException` | the credential is not in `.dlt/secrets.toml` | `make secrets`, then fill it in |
| `no enabled pipeline named ...` | typo, or the pipeline is in another package | `make list` |
| a green run with zero rows | a filter matched nothing | check `_DLT_RUNS.params` against the source's own parameter names |
| a 400 from an API | usually a parameter **name** | the source names the offending parameter in the response body, which is included in the error |
| `COUNT(*)` grows on every run | the merge key is wrong or missing | fix `primary_key` / `merge_key` in the registry |
| wrong rows, no error | a parameter was silently ignored | see below |

**A wrong parameter name is silent; a wrong parameter type is loud.** Many APIs return 200 for an
unrecognised parameter and simply ignore it, so the run succeeds and loads the unfiltered set.
`_DLT_RUNS.params` records what was actually sent, which is the only local evidence.

---

## Next

Once a pipeline loads correctly from your laptop, [MAKE-COMMANDS-SPCS.md](MAKE-COMMANDS-SPCS.md)
covers running the same pipeline inside Snowflake, which is the last step before scheduling it.
