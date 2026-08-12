# WORKFLOW-1: observability and ops layer

The gated record for one piece of work: porting the materialized observability
layer and the ops dashboard into this template, on a demo account that had a
stale, half-finished install of the template on it.

Each gate has a **Scope**, a **Test**, a **Pass** condition and a **Result**.
A gate is not done because the code is written. It is done when its test passes
and the result is written down. Gates that touch the account are marked
**human** and are not run by an agent.

Read this top to bottom if you are picking the work up cold. The
[decision log](#decision-log) explains why the shape is what it is, and
[rollback](#rollback) says how to get back out of each step that changes the
account.

---

## Status

| Gate | What | Runs where | Status |
|---|---|---|---|
| [0](#gate-0-tracking-documents) | This file, plus the backlog | offline | **done** |
| [1](#gate-1-teardown-human) | Teardown the stale install | account, **human** | **done** |
| [2](#gate-2-rebuild-human) | Rebuild from the current template | account, **human** | **done** |
| [3](#gate-3-the-eight-ops-sql-files) | `sql/ops/01`-`08` | offline | **written**, apply-tested at Gate 5 |
| [4](#gate-4-spec-templates-make-target-observabilitypy) | Spec templates, `setup-ops`, `observability.py` | offline | **done** |
| [5](#gate-5-apply-ops-and-take-the-event-table-binding-human) | Apply ops, take the event-table binding | account, **human** | **done**, one issue open |
| [6](#gate-6-pipeline_runs-correctness-human) | `PIPELINE_RUNS` correctness | account, **human** | **done** |
| [7](#gate-7-ops-dashboard) | ops-dashboard | offline, then live | not started |
| [8](#gate-8-docs) | Docs | offline | not started |
| [9](#gate-9-final-sweep) | Final sweep and PR | offline | not started |

**Baseline:** `make test` is 143 tests green before Gate 0 starts. Every offline
gate must leave it green, and most gates add to it.

---

## Gate 0: tracking documents

**Scope.** This file, tracked. `BACKLOG.html`, gitignored, holding deferred work
with the reasoning behind each deferral. Delete `BACK-LOG.md` and migrate its one
item. Gitignore `.docs/OPS-PORT.md`, which is currently untracked *and* unignored,
so it shows up in every `git status` and is one `git add .` away from being
committed with source-project references in it.

**Test.** `make test`; `git check-ignore -v BACKLOG.html .docs/OPS-PORT.md`;
open the HTML from disk with the network disabled.

**Pass.** 143 green. Both paths resolve to a `.gitignore` line. The HTML renders
with no console errors and issues no network requests.

**Deliberately NOT done here.** `WORKFLOW-1.md` is *not* added to the `DOCS`
tuple in `tests/test_docs.py` until [Gate 8](#gate-8-docs). That test asserts
every `make` target named in a doc exists, and this file names `make setup-ops`,
which does not exist until [Gate 4](#gate-4-spec-templates-make-target-observabilitypy).
Adding it now turns the suite red for eight gates.

**Result.** Done, 2026-08-11.

- 143 tests green, `make lint` clean.
- `git check-ignore -v` resolves both: `BACKLOG.html` to `.gitignore:37`,
  `.docs/OPS-PORT.md` to `.gitignore:45`. `git status` is now clean of both,
  where `.docs/OPS-PORT.md` was previously untracked and unignored.
- `BACKLOG.html` holds four items, not the three originally planned. The fourth
  is the helper-function telemetry path, which came out of verifying the
  event-table docs and is the largest open question about this design.
- Self-containment verified **statically**, which is conclusive: zero external
  references of any kind, and the only `<script>` is the non-executable
  `application/json` metadata block, so the page has no capability to issue a
  request. A browser check confirmed rendering and reported a clean console, but
  could not verify the network side, because its monitor does not instrument
  `file://` loads and reported zero requests even for the document itself.

**Two things this gate got wrong, worth recording:**

1. The plan said `AGENTS.md` referenced `BACK-LOG.md` and needed updating. It
   never did. Only `.gitignore` mentioned it, on the entry itself and in one
   comment.
2. `test_no_dead_dotted_module_paths` failed on the first run, on **this file**:
   the Gate 2 prerequisite named a module deleted in the package split. Reworded
   rather than exempted, because the test is right that a doc should not name a
   module that does not exist. That test was added in the previous port after a
   weaker version of it let exactly this class of error through, so it earning
   its place immediately is the intended outcome.

---

## Gate 1: teardown (human)

**Scope.** The account had `setup-base` and `setup-dev` run on 2026-07-18 and
`setup-prod` never run, so it is neither clean nor complete. Rather than
reconcile a half-state, drop it and rebuild.

```sql
-- Databases, warehouse and compute pool are SYSADMIN-owned.
USE ROLE SYSADMIN;
DROP DATABASE DLT_DB;            -- first: job services live in DEPLOY
DROP DATABASE DLT_DEV_DB;
DROP COMPUTE POOL DLT_DEV_POOL;
DROP WAREHOUSE DLT_DEV_WH;

-- Both roles are USERADMIN-owned, so SYSADMIN cannot drop them.
USE ROLE USERADMIN;
DROP ROLE DLT_DEV_ROLE;
DROP ROLE DLT_LOADER_ROLE;
```

Exactly those six objects. Two things about this block are not obvious and were
both confirmed by a read-only pre-flight rather than assumed:

- **`DLT_DB` must go first.** Job services live in its `DEPLOY` schema and are
  cleaned up with the database. Pre-flight found one, `DLT_DEV_SAMPLE`, a
  completed job service owned by `DLT_DEV_ROLE`.
- **The two `DROP ROLE`s need `USERADMIN`.** `SHOW ROLES` reports both as
  `owner: USERADMIN`, while everything else is SYSADMIN-owned. Run as a single
  SYSADMIN batch, the first four statements succeed and the last two fail, which
  leaves the account in a *worse* half-state than it started in: the roles
  survive with all their grants dangling against dropped objects.

**Left alone on purpose:**

- `CDC_TARGET`: ACCOUNTADMIN-owned, backs an unrelated Openflow demo. It is
  also the current account event table, which matters at
  [Gate 5](#gate-5-apply-ops-and-take-the-event-table-binding-human).
- `CDC_DEMO`: SYSADMIN-owned, unrelated to either.

There is **no** `DLT%` user or service identity to preserve. An earlier note
claimed `DLT_DEV_SAMPLE` was a Snowflake-managed `SNOWFLAKE_SERVICE` identity
that had to be left alone. `SHOW USERS LIKE 'DLT%'` returns no rows, and
`SHOW SERVICES` shows `DLT_DEV_SAMPLE` is the job service itself, in
`DLT_DB.DEPLOY`. It is dropped with the database and needs no special handling.

**Test.** `SHOW DATABASES LIKE 'DLT%'`, and the same for roles, warehouses,
compute pools.

**Pass.** All four return zero rows.

**Result.** Done, 2026-08-11. All six objects dropped, all four `SHOW` queries
return zero rows, `CDC_TARGET` and `CDC_DEMO` both intact, and the account
`EVENT_TABLE` still reads `CDC_TARGET.PUBLIC.OPENFLOW_EVENTS` at `level = ACCOUNT`
as expected, since teardown does not touch it.

**The role split was load-bearing, not defensive.** Both `DROP ROLE` statements
succeeded as `USERADMIN`. Had this run as one SYSADMIN batch, the four object
drops would have gone through and both role drops would have failed, which is the
worse-than-starting state described above. Worth noting for the template's own
docs: the teardown path is the one place the setup scripts' `USE ROLE`
self-selection does not help, because there are no scripts, just statements.

---

## Gate 2: rebuild (human)

**Scope.** `make setup-base`, `setup-dev`, `setup-prod`, `sync-apply`,
`image-push`, `tasks-apply`. This is also the first real end-to-end test of the
template as a first-run experience, which is the thing customers actually hit
and the thing that has never been exercised on a clean account.

**Two prerequisites, stated up front because both have bitten before:**

1. `image-push` needs Docker, and Docker Desktop on this machine requires a
   snowflakeinc sign-in. If that blocks, `deploy.yml`'s `build-image` job is the
   fallback.
2. **The image already in the repo must not be reused.** It was pushed
   2026-07-18, before the package split, so it has the old flat module layout
   baked in and would run against a registry schema it does not understand.
   Rebuild it.

**Test.** Object inventory, plus:

```sql
SHOW WAREHOUSES LIKE 'DLT%';     -- resource_constraint, not type
SELECT COUNT(*) FROM DLT_DB.OPS.PIPELINE_REGISTRY;
SHOW TASKS IN SCHEMA DLT_DB.OPS;
```

**Pass.** All objects present. **Both** `DLT_WH` and `DLT_DEV_WH` report
`resource_constraint = STANDARD_GEN_2`. This is the gate that proves the Gen2
fix works on a warehouse created from scratch, rather than on one that happened
to be Gen2 already. Registry has 3 rows. `dlt_task_github_issues` exists and is
`suspended`.

**Result.** Done, 2026-08-11. All checks pass, including `image-push` once
Docker was started. Gates 5 and 6 are unblocked.

| Check | Result |
|---|---|
| `setup-base` | applied, and **idempotent**: a second run completed with zero errors |
| `setup-dev` | `DLT_DEV_DB`, `DLT_DEV_POOL`, `DLT_DEV_WH` created |
| `setup-prod` | `DLT_PROD_DB` (RAW, OPS), `DLT_POOL`, `DLT_WH`, user `DLT_LOADER`. **First time this has ever run on this account.** |
| Gen2 | `DLT_WH` **and** `DLT_DEV_WH` both `STANDARD_GEN_2`, `generation = 2` |
| `sync-apply` | 3 pipelines |
| `tasks-apply` | 1 task, `DLT_TASK_GITHUB_ISSUES`, `suspended`, `USING CRON */30 * * * * UTC` |
| `image-push` | built `linux/amd64` under QEMU (51s) and pushed. Digest `sha256:d5e219d9...`, tag `latest`. |

**Three things this gate established that were previously only reasoned about:**

1. **The `CREATE SERVICE ON SCHEMA DLT_DB.OPS` grant is present on a fresh
   account.** This is the latent bug that would have failed every scheduled Task
   on its first fire, because an unnamed job service is created in the
   *submitting Task's* schema rather than in `DEPLOY`. Confirmed by
   `SHOW GRANTS ON SCHEMA DLT_DB.OPS`.
2. **The Gen2 fix works on a warehouse created from scratch.** `DLT_WH` had never
   existed on this account before this run, so this is not a pre-existing-state
   artifact.
3. **All three registry rows have `TARGET_DATABASE = 'DLT'`.** The reference's
   `WHERE ENABLED AND TARGET_DATABASE <> 'DLT'` would therefore exclude the
   *entire fleet*, not a placeholder row. The Gate 3 inversion is confirmed
   necessary by measurement, not inference.

**A risk that resolved itself.** The plan warned at length that the stale
2026-07-18 image must not be reused. Dropping `DLT_DB` took the image repository
with it, so `SHOW IMAGES IN IMAGE REPOSITORY DLT_DB.DEPLOY.IMAGES` now returns no
rows. There is nothing stale left to reuse by accident.

**Also corrected here.** The registry's columns are `NAME` and `DATASET_NAME`,
not `PIPELINE` and `TARGET_SCHEMA`. `TARGET_DATABASE` does exist, which confirms
the Gate 3 rename target is the right one.

### A real template bug, found by running the rebuild rather than reading it

`make image-push SNOW_CONN=<name>` failed with `No such option: --connection`.

`snow` accepts `--connection` as a **subcommand** option, not a top-level one.
`SNOW_CLI` baked the flag in ahead of the subcommand:

```
snow --connection X spcs image-registry login   -> No such option: --connection
snow spcs image-registry login --connection X   -> works
```

This is safe to bake in for `SNOW`, `SNOW_LOADER` and `SNOW_DEV`, because those
already contain `sql`, so the flag lands after a subcommand. `SNOW_CLI` is the one
variable whose subcommand comes later, at the call site.

**Why it survived until now:** the flag is only emitted when `SNOW_CONN` is set.
With the default connection the prefix expands to nothing and every affected
command works, so a developer on one account never sees it. Four call sites were
broken: `image-login`, `image-push`, `cdc-status` and `cdc-logs`.

Fixed by splitting the variable, so the flag is appended at each call site:

```make
SNOW_CLI      := snow
SNOW_CLI_CONN := $(if $(SNOW_CONN),--connection $(SNOW_CONN),)
```

Worth noting what this says about the test suite: `SNOW_CONN` is documented in
all three runbooks as the way to target a specific account, and nothing checked
that the documented flag actually works with the commands it is documented
against. That is a gap of the same shape as the docs-drift gap found in the
previous port.

---

## Gate 3: the eight ops SQL files

**Scope.** Eight files, offline. The reference implementation is one 810-line
file; this splits the reviewable periphery away from the one large procedure.
The split does not shrink the procedure and does not pretend to. See
[the backlog](#backlog) for that.

| File | Contents | Approx |
|---|---|---|
| `01_event_table.sql` | `DLT_OPS_WH`, `DLT_EVENTS`, change tracking, grants, the binding | 90 |
| `02_log_lines.sql` | `LOG_LINES` + `STREAM_OBS_LOGS` + view | 80 |
| `03_metrics.sql` | `METRIC_SAMPLES` + `STREAM_OBS_METRICS` + view | 80 |
| `04_run_tables.sql` | `TASK_RUNS`, `PIPELINE_RUNS`, `V_TASK_RUNS`, grants | 175 |
| `05_refresh.sql` | `SP_OBS_REFRESH`, `SP_OBS_SWEEP` | 620 |
| `06_refresh_tasks.sql` | `OBS_REFRESH` (triggered), `OBS_REFRESH_SWEEP` | 60 |
| `07_retention.sql` | Three retention objects | 90 |
| `08_cost_tags.sql` | `COST_CENTER` on warehouses, pools, event table, tasks | 60 |

**Invariants that must survive the port.** Each of these is load-bearing and
each one fails *silently* if dropped:

- `APPEND_ONLY = TRUE` on both streams. A standard stream sees every weekly
  retention `DELETE` and re-fires the refresh to process nothing.
- `CONVERT_TIMEZONE('UTC', ...)::TIMESTAMP_NTZ` on the join. The event table
  holds NTZ-as-UTC; `TASK_HISTORY` is LTZ. Without the conversion every row
  reports telemetry-unavailable and looks like a collection failure.
- `RESULT_LIMIT => 10000` on `TASK_HISTORY`. The default is 100 and truncates.
- Both `QUALIFY` clauses, inside their CTEs.
- POSIX ERE only. Snowflake has no `(?:...)`; bracket classes are `[|]`, `[[]`,
  `[]]`.
- Retention object names must not match `DLT_TASK_%`, or they are picked up as
  phantom pipelines by the very layer they support.

**Two corrections to the reference:**

- **Invert the filter.** It reads `WHERE ENABLED AND TARGET_DATABASE <> 'DLT'`,
  which in this template excludes the only real target instead of excluding a
  placeholder.
- **Rename `SPORT` to `TARGET_DATABASE`**, matching the registry column it is
  read from.

**Also decide here.** `logExporters.eventTableConfig.logLevel` for the three
spec templates (`INFO` default, or `ERROR` to cut volume), and document the
ingest limits (1 MB/s per node for logs, 1 MB/s per node for metrics and traces
combined, 16 KiB maximum log record) so that a truncated line is diagnosed as a
limit rather than as a parser bug.

**Test.** `snowflake_sql_execute` with `only_compile` per file, then `make test`.

**Pass.** Eight files compile. `PIPELINE_RUNS` has `TARGET_DATABASE` and no
`SPORT`. No ops task name matches `DLT_TASK_%`. Every `ops/NN` cross-reference
in a comment points at a file that exists.

**Result.** Written 2026-08-11, 1,647 lines across eight files. All structural
checks pass: zero `SPORT` identifiers, every `ops/NN` and `base/NN`
cross-reference resolves, balanced dollar-quoting, no odd-quote lines, no
source-project references, no em-dashes, 143 tests green.

**The compile test could not be run as specified, and that is a real gap.**
`only_compile` wraps the statement in `EXPLAIN`, which rejects DDL and DCL:
`GRANT SELECT ON TABLE ...` fails with `syntax error ... unexpected 'GRANT'`,
which looks like a syntax error in the SQL and is not. `CREATE EVENT TABLE` and
`ALTER ACCOUNT` do compile. So statement-level verification was done another way:

| Statement | How verified |
|---|---|
| `ALTER ACCOUNT SET EVENT_TABLE` | `only_compile`, passed |
| `CREATE EVENT TABLE IF NOT EXISTS` | `only_compile`, passed |
| `GRANT` on a schema, multi-privilege | executed against a throwaway role, then revoked |
| `GRANT SELECT`/`DELETE` on an event table | executed against a throwaway event table, then dropped |
| `ALTER TABLE <event table> SET CHANGE_TRACKING` | executed against the same throwaway |
| The two procedures | structure only. Snowflake does not validate a scripting body at creation, so Gate 5 is the first real test. |

Probes used throwaway objects and roles specifically so that the grants
`ops/01` makes were not pre-applied to `DLT_LOADER_ROLE`. Two grants made during
an earlier probe **were** applied and then revoked, so Gate 5 remains an honest
test of whether `ops/01`'s grant set is complete.

### Three defects found in the reference while porting

1. **The pipeline-membership filter would have matched zero rows.** The reference
   selects pipeline runs with `STARTSWITH(t.PIPELINE, LOWER(stem) || '_')`, which
   assumes the pipeline name embeds its target database (`nfl_schedules` belongs
   to `NFL`). This template does not require that convention: `sample` and
   `pg_public` both target `DLT` and neither name mentions it, which is why
   membership is read from `PIPELINE_REGISTRY` rather than inferred from the
   pipeline name. Replaced with a lookup against `PIPELINE_REGISTRY`, which is
   both correct here and one fewer convention for an adopter to obey. Combined
   with the `<> 'DLT'` filter, the reference's version would have produced an
   empty `PIPELINE_RUNS` in two independent ways.

2. **The claim that no container exit code exists is half right.** The reference
   says `container.state.last.finished.exitcode` "appears in the documentation
   and not in the output". The documentation qualifies it with "if a container has
   restarted previously", and a job container that starts once and exits has no
   previous run. Both observations are correct; the explanation was missing.
   Recorded in `ops/03` as a conditional absence rather than a documentation bug.

3. **A tagging note that is not true here.** The reference states the
   `DLT_TASK_%` tasks are tagged by `generate_tasks.py`. This template's
   generator does not tag anything. `ops/08` records the gap explicitly, and
   notes that it does not break cost attribution, because SPCS credits bill to
   the compute pool and `DLT_POOL` is tagged.

### The 810-line file, split

Extracted verbatim with `sed` rather than retyped, so the parse regex, the two
`CONVERT_TIMEZONE` conversions, `RESULT_LIMIT => 10000` and all three `QUALIFY`
clauses are byte-identical to a working implementation. Only the deliberate
changes were edited in.

| Our file | Lines | From reference `04` |
|---|---|---|
| `04_run_tables.sql` | 183 | 72-164, 759-773 |
| `05_refresh.sql` | 668 | 165-758 |
| `06_refresh_tasks.sql` | 99 | 775-810 |
| `07_retention.sql` | 129 | reference `05_retention.sql` |
| `08_cost_tags.sql` | 119 | reference `08`, dbt and per-target objects removed |

`SP_OBS_REFRESH` is still 546 lines and this split does not change that. The
reason it is not decomposed is recorded in `BACKLOG.html`: every stream read has
to stay inside one transaction, because reading a stream advances its offset on
commit.

---

## Gate 4: spec templates, make target, observability.py

**Scope.**

- `platformMonitor:` at **2-space indent, a sibling of `containers:`**, placed
  immediately after `spec:` in all three batch templates. Uniform placement
  matters: appending instead would require a dedent from 8 to 2 in
  `dlt_dev_job_nosecret.tmpl.yaml`, which is exactly the edit that is easy to
  get wrong and hard to see in review.
- `make setup-ops` under `##@ Snowflake setup`, `CONFIRM=1` guarded, globbing
  `sql/ops/*.sql`, using `$(SNOW)` because the DDL files self-select their role.
  Add to `.PHONY`.
- `observability.py`: fix the wrong module docstring, stamp
  `SNOWFLAKE_SERVICE_NAME` onto each row, document the per-database
  fragmentation, and **guarantee every declared column exists on the first
  load** (see [the first-load problem](#the-first-load-problem)).
- `05_refresh.sql`'s join prefers `SERVICE_NAME` equality where present and
  falls back to the time window.

**Constraint.** Do not put the literal `DLT_PROD_DB` in `dlt_job.tmpl.yaml`
outside a whole-line comment, or
`test_prod_template_takes_its_database_from_the_registry` fails.

**New test.** `platformMonitor` is a sibling of `containers`, not nested inside
it. Nothing checks nesting today, and a mis-nested block still parses as valid
YAML and still has a `containers` key, so the current suite would pass it
happily and the metrics would simply never arrive.

**Test.** `make lint && make test && make emit`.

**Pass.** Green. `build/tasks.sql` contains `platformMonitor` within the inlined
spec. The new nesting test fails when the block is deliberately mis-indented.
Verify the test can actually fail before trusting it.

**Result.** Done, 2026-08-11. 146 tests green (143 plus three nesting tests),
lint clean.

| Item | Outcome |
|---|---|
| `platformMonitor` | All three batch templates, 2-space sibling of `containers`, all five groups. Verified by parsing the YAML, not by grepping the text. |
| `cdc_service.tmpl.yaml` | Deliberately excluded. It is a long-running service, and the layer filters `snow.service.type = 'Job'`. |
| `make setup-ops` | `CONFIRM=1` guarded, and the guard text warns about the account rebinding rather than just listing objects. |
| `build/tasks.sql` | `platformMonitor` inlined at 2 spaces inside `FROM SPECIFICATION $$`. `make tasks-apply` succeeded, so Snowflake accepts the spec. |
| `observability.py` | Module docstring corrected, fragmentation documented, `SNOWFLAKE_SERVICE_NAME` stamped and declared. |
| `05_refresh.sql` join | Now prefers `SERVICE_NAME` equality, falling back to the time window. |

### The nesting test earns its place immediately

Mis-indenting `platformMonitor` into the container and re-running the suite:
**1 failed, 18 passed.** Every other test in the file passed with the bug in
place, including `test_template_is_valid_yaml_once_rendered`, because a nested
block is still valid YAML and the spec still has a `containers` key.

That is the whole argument for the test. The real-world symptom of this mistake
is not an error, it is NULL resource columns appearing days later and looking
like a telemetry collection problem.

### The first-load guarantee already existed and had never run

The plan treated "guarantee every declared column exists on the first load" as
work to do. `_RUN_COLUMNS` already declares `error`, `resources` and `params`,
with the reasoning written out. It was added 2026-08-07, and the `_DLT_RUNS`
table measured during planning was written 2026-07-19, so **the fix postdates the
evidence of the bug.**

So this is not missing work, it is unverified work, and it moves to Gate 6
check (b). Worth stating plainly: the earlier finding that those columns were
absent was true of the old table and is not evidence about the current code.

`service_name` was added to the same dict for the same reason. It is plain text
and would infer correctly, but only if some row ever supplied it, and a local run
has no service name at all.

### Why the join needed two arms rather than a replacement

`SERVICE_NAME` equality is an exact key and the timestamp window is not, so the
temptation is to just swap them. Both are kept because `SERVICE_NAME` is NULL for
anything that ran outside SPCS and for every row written before it was stamped.
The `IS NULL` guards make the arms mutually exclusive, which matters more than it
looks: a row matching both would put two rows in the MERGE source for one
`QUERY_ID`, and that fails the entire refresh with "Duplicate row detected".

---

## Gate 5: apply ops and take the event-table binding (human)

**Scope.** `make setup-ops CONFIRM=1`, then take the account event-table
binding, then prove telemetry lands.

**This gate has an external consequence.** See
[the event-table decision](#why-the-account-event-table-binding). The account's
`EVENT_TABLE` currently points at `CDC_TARGET.PUBLIC.OPENFLOW_EVENTS`. Taking it
stops that demo's telemetry.

**Order matters.** A compute-pool node resolves its event table when the **node**
starts, not when the service starts. Re-running a job on a warm node writes to
the old table and looks like the binding silently failed:

1. `make setup-ops CONFIRM=1`
2. `SHOW PARAMETERS LIKE 'EVENT_TABLE' IN ACCOUNT` reads
   `DLT_DB.OPS.DLT_EVENTS` at `level = ACCOUNT`
3. Suspend `DLT_DEV_POOL` and `DLT_POOL` so their nodes rebind on next start
4. `make run-spcs NAME=sample`

**Test.** Row counts in `LOG_LINES` and `METRIC_SAMPLES`; `MAX(TIMESTAMP)` in
`OPENFLOW_EVENTS` before and after.

**Pass.** Rows in both tables. `OPENFLOW_EVENTS` stops advancing. Expect exactly
one straddling run split across the two tables at the cutover; that is correct,
not a bug.

**Result.** Done, 2026-08-11. All eight files applied, binding taken, telemetry
verified landing in the new table.

| Check | Result |
|---|---|
| `EVENT_TABLE` | `DLT_DB.OPS.DLT_EVENTS`, `level = ACCOUNT` |
| Objects | 5 tables, 1 event table, 3 views, 2 streams, 4 ops tasks all `started` |
| Task names | none match `DLT_TASK_%` |
| `DLT_EVENTS` | receiving: 1799 METRIC, 977 LOG, 42 SPAN, 20 EVENT |
| Previous table | `Job` high-water mark unchanged at `2026-08-06 20:39:12` |
| `LOG_LINES` | 141 `dlt`, 41 `stdlib`, 6 `continuation`, all from `DLT_DEV_SAMPLE` |
| `METRIC_SAMPLES` | `status` 5 metrics, `system_limits` 4, `system` 2 |
| Pool cycling | not needed; both pools were already suspended with zero nodes |

**A missing step in Gate 2.** `make run-spcs` failed first time with
`Failed reading dlt_dev_job_nosecret.tmpl.yaml in stage DLT_DB.DEPLOY.SPECS`.
Dropping `DLT_DB` took the spec stage with it, and neither Gate 2's list nor the
plan included `make dev-spec-upload`. It belongs in the rebuild sequence.

**`targets 0 ok / 1 err` is correct, not a failure.** The full return reads
`last_target_error(DLT): Object 'DLT_PROD_DB.OPS._DLT_RUNS' does not exist`.
No production pipeline has run yet, so dlt has not created that table; the dev
run wrote to `DLT_DEV_DB` instead. The per-target exception handler caught it and
the refresh completed, which is exactly what that handler is for. Gate 6 resolves
it by running the actual Task.

### The exit-code question, settled

The `status` group emitted five metrics and no exit code:

| Metric | Samples | Value |
|---|---|---|
| `container.restarts` | 6 | **0.0** |
| `container.state.finished` | 7 | 0 to 1 |
| `container.state.pending` | 7 | 0 |
| `container.state.running` | 7 | 0 to 1 |
| `container.state.started` | 7 | 0 to 1 |

`container.restarts = 0`, and the documentation emits the exit code only "if a
container has restarted previously". Nothing restarted, so nothing was emitted.
The reference measured a real absence and the documentation describes a real
conditional; both were correct and only the explanation was missing. `ops/03`
now carries it, and this run is the evidence.

**The density warning is literally true.** `container.cpu.usage` got 1 sample and
`container.memory.usage` got 2, against 7 for the static limits, over a run of
about a minute. A `MAX()` over that is a sampled reading. Neither `network` nor
`storage` produced any rows, as `ops/03` predicts.

### OPEN ISSUE: the refresh fires every 60 seconds and the warehouse never suspends

Measured: 8 fires in the 7 minutes after apply, one per minute, and `DLT_OPS_WH`
sits `STARTED`.

The cause is structural, not a bug. `DLT_EVENTS` is now the ACCOUNT event table,
so it receives telemetry from everything in the account, which on this account is
about **21,600 rows per minute** from unrelated workloads.
`SYSTEM$STREAM_HAS_DATA` is therefore permanently true and the trigger fires at
its throttle limit forever, mostly to find no dlt rows at all.

The design assumed a dedicated event table where the only writer is this fleet.
That assumption holds on a greenfield customer account and does not hold on a
shared one.

Cost is roughly 24 XSMALL credits a day for refreshes that usually do nothing.
The one-line mitigation, which keeps the event-driven mechanism and simply
throttles it:

```sql
ALTER TASK DLT_DB.OPS.OBS_REFRESH SUSPEND;
ALTER TASK DLT_DB.OPS.OBS_REFRESH
  SET USER_TASK_MINIMUM_TRIGGER_INTERVAL_IN_SECONDS = 900;
ALTER TASK DLT_DB.OPS.OBS_REFRESH RESUME;
```

Freshness drops from about a minute to about 15. The template should make this
interval a documented decision rather than a constant, because the right value
depends on whether the account's event table is dedicated.

**Also settle here, cheaply.** Whether `container.state.last.finished.exitcode`
is emitted at all. The reference asserts no container exit code exists anywhere
and regex-parses `EXIT_STATUS` out of `TASK_HISTORY.ERROR_MESSAGE` instead. The
docs list that metric in the `status` group, but qualify it with "if a container
has restarted previously", so the reference may have measured a real absence
rather than a documentation error. One query answers it, and if the metric is
there it is a better source than a regex over an error string.

**Result.** Done. 147 passed, 1 skipped, up from 145 because this file adds two
parametrised cases to the docs suite.

The three zero-row queries are replaced and each one was re-run against the live
account rather than eyeballed: 770 rows, 6 rows, and real fleet output where all
three previously returned nothing. Details are in the Gate 8a notes above, along
with the two extra dead filters found while fixing them (`snow.executable.type =
'spcs'` matches nothing because the attribute is null for SPCS containers, and
`snow.service.type` arrives as `Job` on LOG and METRIC rows but `JOB` on EVENT
rows, so equality on it is a trap).

`github_issues` is gone from the six template docs. It was replaced with `my_api`
as an explicitly labelled placeholder rather than deleted, because several passages
were teaching the credential and EAI binding and there is no `rest_api` pipeline in
the template to teach it with. Each such passage now says so. Left alone in
`.docs/`, which is vendored dlt documentation where `github_issues` is upstream's
own example.

`setup-ops` was missing from the README setup sequence entirely, so an adopter
following it never learned the observability layer exists. Added as step 4 with the
account-rebinding warning inline, and the "or run the files directly" line now
lists `sql/ops`. `dev-spec-upload` turned out to be documented already, in the
develop-in-Snowflake sequence and in `MAKE-COMMANDS-SPCS.md`, so the earlier note
claiming it was absent was wrong.

**This file is now under docs-drift enforcement, which immediately failed.** Adding
it to `DOCS` put it under `test_documented_make_targets_exist`, whose pattern was
`\bmake\s+([a-z-]+)` over the whole document. That is fine for command-oriented
runbooks and wrong for a narrative one: it flagged the ordinary English phrases
"make target", "make the" and "make this" as command references.

That is not hypothetical prose, incidentally. Writing this very paragraph tripped
the check a second time, because the three phrases were quoted in backticks, which
is indistinguishable from a real command. They are in plain quotes above for that
reason.

Fixed by extracting code regions first, fenced blocks and inline spans, then
matching inside them. Tightening the pattern instead would have silently lost real
references, and two live cases prove it: `eval "$(make snow-env CONN=my-conn)"` is
mid-line inside a fence, and `make lint && make test && make emit` puts three calls
in one inline span, so a non-greedy single regex sees only the first. Measured
across all six docs, code-region extraction finds every target the loose pattern
found and zero prose. The docs-site check above had already hit this exact problem
in JSX and solved it the same way, which is the precedent followed here. Confirmed
the test still fails on an invented target afterwards.

### Interlude: structured container logs

Not in the original scope. Chasing the zero-row docs queries turned up the reason
they returned nothing, and it was worth fixing at the source rather than
documenting around.

**What was wrong.** `configure_logging` picks `SnowflakeLogFormatter` by trying to
import `snowflake.telemetry`, and the package was neither a dependency nor
installed by the Dockerfile. So the plain-text branch was taken everywhere, SPCS
included, and the docstring claimed the opposite. Measured before the change: of
770 container log rows, **zero** carried `RECORD:severity_text` or
`RECORD_ATTRIBUTES:pipeline`.

**Why it mattered more than it looked.** SPCS makes one event-table row per line
of stdout, so a plain-text traceback arrives as N rows and only the first has a
parseable severity prefix. 236 of 499 parsed lines were unclassifiable
`continuation` rows with no severity: nearly half the log volume, concentrated on
exactly the records you read when something breaks.

**The fix.** A `telemetry` extra, installed by the Dockerfile and deliberately not
by a local `uv sync`. The import is the switch, so containers emit JSON and
`make run-local` stays readable, with no environment sniffing to keep in sync.
Installing the extra locally does switch local output to JSON, which is the one
surprising consequence and is written down where the extra is declared.

**`sql/ops/05` needed no change.** Its `structured` branch already reads
`RECORD:severity_text`, `SCOPE:name` and `RECORD_ATTRIBUTES:"pipeline"` first, and
its final MESSAGE arm returns `VALUE` unchanged with a comment saying that is
correct for structured rows. The four-shape parse anticipated this exactly.

**Verified end to end, not inferred.** The package was confirmed present inside the
built image, then a real pipeline was run and a real failure forced:

| | before | after |
|---|---|---|
| rows with `severity_text` | 0 | populated |
| a 9-line traceback | 9 `continuation` rows, no severity | **1** row, `ERROR`, `exception.type`, 575-char trace |
| `continuation` row count | 236 | 239 after two failing runs, so tracebacks stopped fragmenting |

**One real bug found by doing it.** The traceback landed with `pipeline` as the `-`
placeholder, which `ops/05` then `NULLIF`s away, leaving the failure
unattributable. Cause: the batch loop logs via the module logger rather than the
pipeline-scoped adapter. Fixed by passing `extra={"pipeline": spec.name}`, and
proved by the before-and-after rows sitting side by side in the event table: the
14:52 run shows `-`, the 15:07 run shows `pg_public`. The documented
fleet-errors-by-pipeline query now returns a real attributable error.

**The 16 KiB limit, and two wrong answers before the right one.** I first said the
cap was 1 MB, then corrected to **16 KiB per record** for SPCS container logs,
which is right: the 1 MB figure is the general telemetry payload limit and 1 MB/s
is per-node throughput. But I then asserted that an oversized record is silently
reduced to `TIMESTAMP`, `RECORD_TYPE` and `RESOURCE_ATTRIBUTES`. That is the
documented behaviour of the **1 MB** limit, and I transferred it to the 16 KiB one.
Snowflake documents the threshold but not the behaviour, so that was an inference
presented as a fact, in a load-bearing comment.

Settled by probing a container directly with single lines from 1 KB to 100 KB, in
both plain and JSON form. An oversized line is **split** into consecutive rows of
at most 16,384 bytes and nothing is lost:

| emitted | rows | shape |
|---|---|---|
| 16,000 B | 1 | intact; JSON parsed, `severity_text` present |
| 16,500 B | 2 | 16,384 + 116 |
| 20,000 B | 2 | 16,384 + 3,616 |
| 40,000 B | 3 | 2 x 16,384 + 7,232 |
| 100,000 B | 7 | 6 x 16,384 + 1,696 |

Every byte was accounted for across `VALUE` and `RECORD_ATTRIBUTES`. Nothing was
dropped and nothing was reduced to three columns.

The consequence for structured logs is the part that matters: splitting cuts the
JSON mid-string, so the first chunk no longer parses and SPCS falls back to
unstructured for the whole line. At 16,000 bytes `RECORD:severity_text` was
present; at 16,500 it was null with raw JSON text in `VALUE`. So an oversized
record keeps its bytes but loses `severity_text`, `attributes.pipeline`,
`exception.type` and `exception.stacktrace`, degrading into precisely the multi-row
shape that `LOG_FORMAT` already classifies as `continuation`.

Reaching it needs a very large exception message, which appears twice per record.
Depth is not the risk: Python collapses repeated frames, and a 500-deep recursion
measured 4.9 KB. The observed real traceback was 575 bytes.

Compute pools were suspended afterwards and the probe service dropped.

---

## Gate 6: `PIPELINE_RUNS` correctness (human)

**Scope.** Three risks converge on this gate, so it is worth running
deliberately rather than assuming Gate 5 covered it.

`EXECUTE TASK DLT_DB.OPS.dlt_task_github_issues`. This works while the task is
suspended, so there is no need to resume a schedule to test it.

Five checks:

| # | Check | Why it can fail |
|---|---|---|
| a | `ROW_COUNTS` is a **VARIANT** | dlt normalizes a dict into `ROW_COUNTS__<resource>` child columns unless the column is typed `json` |
| b | `ERROR`, `RESOURCES`, `PARAMS` exist | [the first-load problem](#the-first-load-problem) |
| c | The run appears in `TASK_RUNS` | telemetry join, timezone conversion |
| d | It appears in `PIPELINE_RUNS` with `TARGET_DATABASE = 'DLT'` | proves the inverted filter |
| e | `OUTCOME_DISAGREES = FALSE`, `SERVICE_NAME` populated | proves the equality join is in use, not the fallback |

**Pass.** All five.

**Result.** Done, 2026-08-11. All five pass against a **successful** production Task
run of `sample` (68s, `SUCCEEDED`).

| # | Check | Evidence |
|---|---|---|
| a | `ROW_COUNTS` is VARIANT | `{"_dlt_pipeline_state": 1, "customers": 5, "orders": 5}` as one VARIANT, not `ROW_COUNTS__*` columns |
| b | `ERROR`, `RESOURCES`, `PARAMS` exist | all present on first load, plus `SERVICE_NAME` |
| c | run in `TASK_RUNS` | 4 merged |
| d | `PIPELINE_RUNS` has `TARGET_DATABASE = 'DLT'` | confirmed, so the inverted filter is right |
| e | `OUTCOME_DISAGREES = FALSE`, `SERVICE_NAME` set | `JOB_01C651DB010A75DA000DF46B05FDE0EA` |

Beyond the five: `ROWS_LOADED = 10` correctly excludes `_dlt_pipeline_state` from the
11 counted, `DURATION_S = 68` against `CONTAINER_SPAN_S = 59` yields 9s startup
overhead, `LOG_LINES = 171`, `TELEMETRY_AVAILABLE = TRUE`.

### Two latent production bugs found, neither related to observability

**1. `CREATE SCHEMA` was missing on `DLT_PROD_DB`.** A pipeline's dataset comes from
its registry `dataset_name`, and prod only created `RAW` and `OPS`. Any pipeline whose
dataset is anything else dies at `step=load` with "Your primary role DLT_LOADER_ROLE
must have CREATE SCHEMA granted on DATABASE DLT_PROD_DB".

`dev/01_dev_db.sql` has always granted this so dlt can create `DEV_<user>` schemas.
Prod needed it for the same reason and never had it, so **no scheduled pipeline using a
non-default dataset could ever have succeeded.** Both registry examples that carried a
schedule would have hit it: `github_issues` targets `RAW_GITHUB` and `sample` targets
`RAW_SAMPLE`. It stayed hidden because `github_issues` failed on its placeholder token
first, so the run never reached the load step.

dlt reports it as `SchemaUpdateTransientError`, which is misleading. Retrying cannot
grant a privilege.

**2. `ops/05` broke on a `_DLT_RUNS` that predates `SERVICE_NAME`.** Committed
separately. The cause is worth keeping: `_DLT_RUNS` is created by dlt on first run, so
its column set reflects whichever IMAGE last wrote to it, not what the current code
declares. Editing `observability.py` without `make image-push` leaves the two out of
step, which is exactly what happened here.

### A design gap this exposed

`sample` could not be scheduled at all without scaffolding. Validation requires
`secret`, `env_var` and `external_access` once `schedule` is set, and
`dlt_job.tmpl.yaml` hardcodes a `secrets:` block, so prod has no credential-free
variant the way dev has `dlt_dev_job_nosecret.tmpl.yaml`.

The field comment in `models.py` says "All three are optional because `sample` needs
none of them", and validation then forbids scheduling it. The rule conflates
"scheduled" with "needs external credentials".

Worked around with placeholder objects (`SAMPLE_NOOP_EAI`, `DLT_DB.OPS.SAMPLE_DUMMY`)
that the container never reads, and a temporary `schedule` on `sample`. **That
scaffolding is not a template change and must be reverted.** The real fix is a prod
nosecret template plus validation that only demands what the pipeline actually needs.

### GitHub removed

`github-registry.yml` and `sql/sources/github/` deleted, and the account objects
(task, secret, EAI) dropped. Consequences to finish at Gate 8:

- The template now has **no REST API example at all**, which
  `test_registry_smoke.py` reports honestly as `SKIPPED: no rest_api pipelines in the
  registry`. For a template whose main use case is API ingestion, that gap needs
  filling with a credential-free or self-hosted example.
- README, the three runbooks and three docs-site pages still reference `github_issues`.

### Also missing from the Gate 2 rebuild list

`make dev-spec-upload` and `make setup-source` were both absent and both required:
the first for `run-spcs`, the second because the registry references an EAI and secret
that `setup-prod` does not create.

---

## Gate 7: ops-dashboard

**Scope.** Port the app, strip dbt, genericize. Delete 8 dbt files; edit 8 more
(routes, client, types, `TopBar` nav, four `Fleet.tsx` blocks, `datasource.py`,
`main.py` plus 2 helpers, the CSS section). Genericize the connection default,
the brand string, the `registry.json` / `runs.json` fixtures, and the assertions
in 5 test files that hardcode the source project's domain. Fix 12 stale
`V_PIPELINE_RUNS` comments describing an object the code no longer queries.

**Expected, not a bug.** `registry.py` filters `SCHEDULE IS NOT NULL` and only
`sample` is scheduled, so the dashboard shows **one** pipeline. `pg_public` is
deliberately unscheduled and is correctly absent.

**Test.** `make -C ops-dashboard test && make -C ops-dashboard lint`, then a live
run.

**Pass.** Green in fixture mode with no Snowflake connector import at all, which
is what makes the suite runnable in CI. Then every endpoint answers against the
live account with the Gate 6 run visible.

**Result.** Done. 80 files copied, 8 dbt files deleted, 38 API tests pass (up from
34), `ruff` clean, `tsc --noEmit` clean, `oxlint` 0 warnings, production build
succeeds, root suite back to its 145 passed / 1 skipped baseline. All 10 live
endpoints return 200 against the real account.

Both halves of the rename were done in parallel and independently reached the same
decision: rename the whole external surface, not just the payload field. So
`/api/sports` became `/api/targets`, `?sport=` became `?target=`, and
`/api/pipelines/{sport}/{name}` became `/api/pipelines/{target}/{name}`. Verified
they actually agree, because a query-param mismatch is the dangerous case: FastAPI
would fall back to the `"all"` default rather than erroring, so the filter would
quietly stop working instead of failing loudly. `?target=NOPE` returns 404, so the
guard is real and not a silent fallback.

Five defects found, four of them latent in the source project:

1. **`_normalize` did not rename `target_database` to `target`.** The single most
   valuable find, and fixture tests structurally cannot catch it: `db.query`
   lowercases column names but does not rename them, so fixture rows carried
   `target` while live rows carried `target_database`. Every consumer doing
   `row["target"]` raised `KeyError` **against a real account only**. Two endpoints
   were dead. Found by running the API in live mode, which is why that step exists
   rather than trusting a green suite. Pinned by
   `ops-dashboard/api/tests/test_datasource.py`, and the
   test was proved to fail with the fix reverted.

2. **`db.py` hardcoded the source project's connection name** as the default. A
   fresh clone would try to open a connection named after a personal project. Now
   resolved from `OPS_DASHBOARD_CONNECTION` or the toml's default connection.

3. **The connector only falls back to the default connection when `connect()` gets
   no keyword arguments at all.** Measured, and counter-intuitive: passing anything,
   including `client_session_keep_alive`, makes it skip the toml and fail with "User
   is empty, but it must be provided". Since the UTC session parameter is not
   optional here, a bare `connect()` was not available, so the default name is now
   looked up through `CONFIG_MANAGER`. Both the wrong turns are recorded in the
   comment because the working code looks needlessly indirect without them.

4. **`reference()` in `PipelineDetail.tsx` threw during render.** `reduce` with no
   seed on an array that is empty for a pipeline with no runs and an empty heatmap.
   The page's no-runs branch sits far below the throw, so it was unreachable.
   Confirmed the real `TypeError: Reduce of empty array with no initial value`
   rather than assuming it. A newly scheduled pipeline before its first fire is the
   reachable trigger. A scan for the same class across the whole web source found
   every other `reduce` seeded and no unguarded `Math.max(...spread)`, `JSON.parse`,
   or non-null index assertions.

5. **`Pipelines.tsx` built `/runs/null`.** It tested that a latest block existed but
   not that it had a `query_id`, so a `missed` or `upcoming` block rendered a dead
   link. `TimelineBoard.tsx` already did this correctly, so it was an inconsistency
   within the source, not a deliberate difference.

Also corrected: 10 `V_PIPELINE_RUNS` references, two of which described the
superseded per-target-view architecture rather than the one-table-plus-
`TARGET_DATABASE` design, and one of which was user-visible chrome. Every Snowflake
object the dashboard names, in SQL and in UI text alike, was cross-checked against
`SHOW OBJECTS IN SCHEMA DLT_DB.OPS` and exists. `deploy/sql/01_ops_role.sql` was
rewritten: the dbt grants and all three per-target `DBT_TRIGGER_LOADS` blocks are
gone, and the header now states that adding a pipeline or a whole new target
database needs nothing in that file, which is the actual consequence of the
`TARGET_DATABASE` design.

`test_no_stale_module_paths` caught the port artifact I would otherwise have
shipped: `db.py` cited `pipelines/common/snowflake_session.py` prefixed with the
source project's own directory name, so the path did not resolve in this repo. Fixed
the path rather than exempting the file, same as at Gate 3.

Then the same test exposed a gap in itself, which this gate is the first to hit.
Its `\b` prefix also matches immediately after a slash, so a correctly written
nested path under `ops-dashboard/api/tests/` had its tail extracted as though it
began at `tests/`, and the test failed the doc for naming the file **correctly**.
Replaced `\b` with a negative lookbehind and added `ops-dashboard` to the prefix
list, so the new tree is checked rather than allowlisted. Confirmed the test still
fails on a genuinely bogus path afterwards, since a stale-reference test that has
stopped detecting anything is worse than no test.

**Not verified.** Page rendering. The static substitutes used were `tsc`, the
linter, a production build, and driving every endpoint with a live test client,
which together cover the data-shape and type defects but not visual layout.

---

## Gate 8: docs

**Scope.** Replace, do not append. The docs site currently contains three
queries that match zero rows, and a reader cannot tell that from looking:

| Location | Problem |
|---|---|
| `SpcsTab.tsx:14,38,49` | pins `snow.service.name = 'DLT_LOADER_JOB'`; prod job services are **unnamed**, so the real value is `JOB_<uuid>` |
| `MultiPipelineTab.tsx:24` | reads `ops.raw._dlt_runs`, which does not exist |
| `MultiPipelineTab.tsx:46` | `LIKE 'DLT_JOB_%'`, which matches neither the dev nor the prod naming |

Then README, `MAKE-COMMANDS-PROD.md`, `AGENTS.md`, and **now** add
`WORKFLOW-1.md` to the `DOCS` tuple in `tests/test_docs.py`.

**Test.** `make test`, plus `make plan` twice for byte-identical output.

**Pass.** Green with this file under docs-drift enforcement. Every `make` target
named in this file exists.

**Result.** _pending_

---

## Gate 9: final sweep

**Scope.** Run the suite from the repo root, from `tests/`, and from an
unrelated working directory. dlt resolves `.dlt/` relative to cwd and caches
its run context on first use, so a cwd-coupled test passes from one directory
and fails from another. Grep for source-project references and stale module
paths. Commit layered by concern, then open the PR.

**Pass.** Green from all three directories. `make plan` byte-identical across
runs. No stale references.

**Result.** _pending_

---

## Decision log

### Why materialized, not views

The build guide specifies views over the event table. The reference
implementation it was written against has since moved to streams plus a
triggered task writing real tables, and measured its reason: the view path cost
4.6 to 6.0 seconds per dashboard page load, because every page re-parsed raw
telemetry. Materializing moves that work to once per arriving batch. The guide
is stale; the code is the specification.

### Why the account event-table binding

SPCS honours **only** the account-level `EVENT_TABLE` parameter. This was
initially a measured claim in the reference, and initially suspect: the
reference also documents that a node binds its event table at node start, which
would produce the same observation on a warm node regardless of whether a
database-level binding works. The documentation settles it independently. Every
SPCS telemetry path (container logs, platform metrics, platform events,
application metrics and traces) is documented against "the event table
configured for your account", each with `SHOW PARAMETERS ... IN ACCOUNT`. The
decisive detail is that the same page **explicitly documents** schema, database
and account inheritance for `LOG_EVENT_LEVEL` and says nothing of the kind for
`EVENT_TABLE`. Snowflake documents inheritance where it exists.

Two alternatives avoid touching the account, and both were rejected for the same
structural reason rather than on preference:

1. **Read the existing account event table** with a `SELECT` grant.
2. **The `!SPCS_GET_LOGS` / `!SPCS_GET_METRICS` / `!SPCS_GET_EVENTS` helper
   table functions**, which need only `MONITOR` on the service and explicitly
   "do not need access to the entire event table".

Both force the views design back. A stream requires `CHANGE_TRACKING` on its
source, which cannot be set on a table you do not own, and no stream can sit on
a table function at all. **Materialization requires an event table you control.**

This is worth knowing rather than re-deriving, because the helper-function path
is genuinely the better answer for an adopter on a shared or governed account
where `ALTER ACCOUNT` is not available. That tradeoff is recorded in
`01_event_table.sql` and in [the backlog](#backlog).

### Comment style for the ops files

**Forward-looking rationale only.** Keep every load-bearing invariant and the
performance reasoning that justifies the architecture, but state it in the
present tense. The reference records its own evolution at length: "this stopped
being a view", "an earlier version of this file claimed", "considered again and
rejected again", "the era paid off exactly as predicted". Thirteen such markers
across seven files.

Those are good engineering notes and they are the changelog of a project the
customer has never seen. "This stopped being a view" carries no information for
a reader who never had a view. So the reasoning survives and the autobiography
does not:

```
-- reference:  WHY THIS STOPPED BEING A VIEW
--             The original view was the right call at 74,000 rows...
-- template:   WHY TABLES AND NOT VIEWS
--             Parsing on read costs 4.6 to 6.0s per uncached query...
```

Superseded-rationale paragraphs are dropped outright rather than preserved as
corrections, with one exception: where the reference's *stated reason* is wrong
and the *conclusion* is right, the correct reason replaces it. See below.

### No database-level event-table binding

The reference sets both, calling the database-level one "belt and braces, and
free". The template sets **only** the account binding, with a comment recording
that the database-level one was measured to have no effect on SPCS.

Free is true, but a file that spends twenty lines proving a database-level
binding does nothing for SPCS and then sets one anyway teaches the opposite of
its own finding to anyone who skims it.

### Why the shared event table cannot feed this design, corrected

The reference gives three reasons for an owned event table. The third is
**change tracking cannot be set on an object in the SNOWFLAKE database, and a
stream requires it**. That reason is false, and it was repeated here before
being checked.

Measured 2026-08-11. As ACCOUNTADMIN, an `APPEND_ONLY` stream on
`SNOWFLAKE.TELEMETRY.EVENTS` was created successfully and returned 4,557,131
rows. Streams on the shared event table work.

The conclusion survives for a different reason. With `USE SECONDARY ROLES NONE`,
`DLT_LOADER_ROLE` cannot see `SNOWFLAKE.TELEMETRY` at all, **even with
`IMPORTED PRIVILEGES ON DATABASE SNOWFLAKE`** granted; that privilege reaches
`ACCOUNT_USAGE` but not `TELEMETRY`. A task runs the owner's primary role alone,
and the ops layer is loader-owned and task-driven. So the shared table is
unreachable in exactly the execution context that matters.

**This is also a warning about how to test.** The first loader-role probe
appeared to succeed, because an interactive session carries secondary roles and
resolved the shared table through one of them. The reference documents this trap
for its `ACCOUNT_USAGE` grant; the same trap invalidates any privilege test run
interactively without disabling secondary roles first. Reasons 1 (retention
policy scoping) and 2 (ownership and grants) were never in doubt.

### The first-load problem

dlt does not create a column that receives no data. On a healthy first run,
`ERROR`, `RESOURCES` and `PARAMS` do not exist in `_DLT_RUNS` at all, and the
reference's `PIPELINE_RUNS` merge selects two of them. The reference never hit
this because its account failed early, so the columns existed from the start.

**A template must not ship an observability layer that only works after its
first failure.** Gate 4 guarantees the declared columns exist on the first load;
Gate 6 verifies it against a genuinely fresh database.

The same mechanism explains why `ROW_COUNTS` needs to be typed `json`
explicitly: left inferred, a dict normalizes into one child column per resource,
so the schema changes shape depending on which resources ran.

### What was checked and turned out to be wrong

- **`finished_at` needs a retype.** It does not. `INFORMATION_SCHEMA.COLUMNS`
  reports `TIMESTAMP_TZ`; dlt inferred it from the ISO string. Dropped from
  scope as a no-op. Only checking the live account caught this.
- **Routing `setup-source` through a role-scoped `snow` invocation fixes its
  ACCOUNTADMIN/SYSADMIN span.** It cannot. The DDL files self-select with
  `USE ROLE`, so the unscoped invocation is already correct.

---

## Rollback

| Gate | To undo |
|---|---|
| 0 | `git checkout .gitignore`, `rm WORKFLOW-1.md BACKLOG.html`, restore `BACK-LOG.md` from git |
| 1 | `UNDROP DATABASE` for both, within the retention window. Roles, warehouse and pool must be recreated by re-running setup. |
| 2 | Re-run [Gate 1](#gate-1-teardown-human) |
| 3-4 | Offline only; `git checkout` |
| 5 | `ALTER ACCOUNT SET EVENT_TABLE = CDC_TARGET.PUBLIC.OPENFLOW_EVENTS;` then suspend both pools so nodes rebind |
| 6 | Nothing to undo; read-only plus one task execution |
| 7-9 | Offline only; `git checkout` |

**The one irreversible-in-practice step** is the window between Gate 5 and its
rollback: anything reading `OPENFLOW_EVENTS` is blind for that period, and the
telemetry generated during it lands in `DLT_EVENTS` instead. Confirm the Openflow
demo is finished with before starting Gate 5, not after.

---

## Backlog

Deferred work lives in `BACKLOG.html` at the repo root, which is gitignored. It
currently holds:

- A Docker-based PR gate, so that a PR verifies the image builds and runs.
- Decomposing `SP_OBS_REFRESH`, with its precondition and the stream-drain risk.
- Platform events as a structured alternative to parsing log text.
- The helper-function telemetry path, for accounts where `ALTER ACCOUNT` is not
  available. This is the largest open question about the design rather than a
  tidy-up, so it is worth reading before extending the ops layer further.
