# Running pipelines in SPCS

The second of three runbooks. Read [MAKE-COMMANDS.md](MAKE-COMMANDS.md) first for what the flags
mean and how to check a load; this file covers only what is different when the runner is a
container inside Snowflake rather than your laptop.

This is the step between "it works on my machine" and
[scheduling it](MAKE-COMMANDS-PROD.md). It exercises the image, the spec, the registry table, the
mounted secret and the network path — everything a Task depends on — while you are still watching.

---

## What changes, and what does not

**Does not change.** The pipeline names, the resource names, the parameters, the merge keys, the
destination dataset, and `_DLT_RUNS`. A load run through SPCS is indistinguishable from one run
locally.

**Does change.**

| | Local | SPCS |
|---|---|---|
| Target | `run-snowflake` | `run-spcs` |
| Credentials | your `snow` connection + `.dlt/secrets.toml` | a Snowflake `SECRET` mounted into the container |
| Network | your laptop | an External Access Integration |
| Config source | `registries/*.yml` | `DLT_DB.OPS.PIPELINE_REGISTRY` |
| Code | your working tree | whatever is in the image |
| `GROUP=` | supported | **not supported**, one `NAME=` per run |
| Failure output | your terminal | `SYSTEM$GET_SERVICE_LOGS` |

Rows three and four are the ones people forget. **The container never reads your working tree.**
Editing a registry file or a Python module changes nothing about an SPCS run until you redeploy the
thing that carries it.

---

## Before you run anything: what needs redeploying

Four artefacts live in Snowflake, and each has its own trigger. Skipping one is the most common
reason an SPCS run behaves like an older version of the repo.

| You changed | Redeploy with | Why |
|---|---|---|
| `pipelines/*/registries/*.yml` | `make sync-apply` | the container reads the table, not the file |
| any `pipelines/**/*.py` | `make image-push` | the image ships the code |
| `deploy/spcs/dlt_dev_job*.tmpl.yaml` | `make dev-spec-upload` | the spec is read from the stage |
| a brand-new source | `make setup-source SOURCE=<name> CONFIRM=1` | its secret and EAI must exist first |

Nothing warns you. A registry edit without `sync-apply` runs the previous config and reports
success.

**Verify a sync landed:**

```sql
SELECT name, source, schedule, target_database, secret, env_var, external_access
FROM DLT_DB.OPS.PIPELINE_REGISTRY WHERE enabled ORDER BY name;
```

Compare the row count against `make list`. They are generated from the same files, so a difference
means the sync did not run.

**Verify a spec upload landed.** Do not compare checksums. Internal stages encrypt at rest, so
`LIST` reports the md5 and size of the *ciphertext*. Compare the size against your local file
rounded up to the next 16-byte block.

```sql
LIST @DLT_DB.DEPLOY.SPECS;
```

**The pool must be awake:**

```bash
make dev-pool-status             # state must be ACTIVE or IDLE
```

A pool resuming from suspended takes a minute or two, and each `run-spcs` starts a fresh
container, so a long pause between commands costs a restart.

---

## The run itself

```bash
make run-spcs NAME=sample        # credential-free, needs no secret and no EAI
make run-spcs NAME=my_api        # a pipeline you add: secret and EAI come from its registry entry
```

Neither shipped pipeline carries a `secret`, so `sample` is the one that runs here on a fresh
clone. `my_api` above stands for a source you add, which is where the registry-supplied secret
and EAI start to matter.

**You do not pass the secret, the env var or the EAI.** `run-spcs` reads all three from the
registry, so a dev run takes the same single argument a scheduled Task does — which is the point,
because it means you are testing the thing that will actually run at 09:00.

They remain available as overrides for the case where you are testing a credential that is not in
the registry yet:

```bash
make run-spcs NAME=my_api \
  SECRET=DLT_DB.OPS.MY_API_TOKEN \
  ENVVAR=SOURCES__MY_API__TOKEN \
  EAI=MY_API_EAI
```

`SECRET` and `ENVVAR` are all-or-nothing; setting one without the other fails at submission with
guidance rather than inside the container.

**`ENVVAR` is not arbitrary.** It must match the `secret:` path in the registry, uppercased with
dots replaced by double underscores. `token: "secret:sources.my_api.token"` becomes
`SOURCES__MY_API__TOKEN`. Get it wrong and the container starts, runs, and fails inside dlt
with a `KeyError` rather than failing at submission time.

**Do not collapse the overrides into one shell variable.** The obvious shortcut —
`SEC='SECRET=... ENVVAR=...'` then `make run-spcs NAME=x $SEC` — is a bash idiom that silently does
the wrong thing in zsh, which does not word-split unquoted parameter expansions. `$SEC` arrives as
a single argument and the whole string becomes the value of `SECRET`. Every command then fails with
`SECRET set but ENVVAR missing`, which does not obviously point at quoting.

---

## Reading the output

The target echoes what it resolved before it submits anything:

```
  pipeline=my_api dataset=DEV_TGORDONJR template=dlt_dev_job.tmpl.yaml eai=MY_API_EAI
```

Check that line. It is the only place the resolved secret, template choice and EAI appear before
the load happens.

Then, as with a local run:

```sql
SELECT pipeline, status, resources, params, row_counts::string AS counts, error, finished_at
FROM DLT_DEV_DB.OPS._DLT_RUNS
WHERE finished_at > DATEADD(hour, -6, CURRENT_TIMESTAMP())
ORDER BY finished_at;
```

### Container logs

```sql
SELECT SYSTEM$GET_SERVICE_LOGS('DLT_DB.DEPLOY.dlt_dev_<pipeline>', 0, 'dlt');
```

The service name is `dlt_dev_` plus the pipeline name, and `dlt` is the container name.

Three lines worth finding:

- `resolving pipeline specs from table` confirms the container read `PIPELINE_REGISTRY` rather
  than a bundled YAML file.
- `starting pipeline (source=..., dataset=..., resources=..., params=...)` is the run's own
  account of what it was told to do. Compare it against what you typed.
- `resolved runtime tokens` shows what any `{today}`-style token became.

**Read the logs before re-running a failure.** `run-spcs` drops the previous job service on each
invocation, so re-running destroys the evidence of why the last one failed.

---

## When something fails

Failures land in one of two places, and which one tells you a lot before you read anything else.

**Failed at submission**, with a SQL error and no service created. The statement was wrong or a
grant is missing. Nothing ran, nothing was billed.

**Failed inside the container**, with a job that was created and then errored. The statement was
fine; the pipeline or its environment is the problem. Logs exist.

| Message | Cause | Fix |
|---|---|---|
| `SECRET ... does not exist or not authorized` | missing `READ` on the secret | `GRANT READ ON SECRET ... TO ROLE DLT_DEV_ROLE` |
| `no enabled pipeline named ...` | registry table out of date | `make sync-apply` |
| `KeyError` from `dlt.secrets` | `env_var` does not match the registry `secret:` path | fix the registry, re-sync |
| connection timeout to the source | EAI not attached, or the host is not in the network rule | check `external_access`; the `VALUE_LIST` needs the **port** |
| `syntax error ... unexpected 'EXTERNAL_ACCESS_INTEGRATIONS'` | clause order | it belongs **before** `FROM`, not after the template file |
| `Unable to render service spec ... TemplateSyntaxError` | a Jinja delimiter inside a template comment | braces belong only in the spec body, never in the header prose |
| `ImagePullBackOff` / job pending forever | no image pushed for this platform | `make image-push`; SPCS pools are x86_64, so the build must be `linux/amd64` |
| job pending a minute or two | pool resuming | normal after idle |
| ran fine, wrong row counts | a parameter was silently ignored | check `_DLT_RUNS.params` |

**`does not exist or not authorized` is one message for two different problems.** Do not go
hunting for a typo in the object name first — `SHOW GRANTS ON SECRET <name>` answers it in one
query. Mounting a secret needs `READ`, not `USAGE`.

---

## Next

Once a pipeline runs cleanly in a container with its registry-supplied secret and EAI, it is ready
to schedule. [MAKE-COMMANDS-PROD.md](MAKE-COMMANDS-PROD.md) covers Tasks, ownership and what to
watch.
