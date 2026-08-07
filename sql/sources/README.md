# sql/sources/

Per-source DDL. One directory per upstream system, each holding the same three files:

```
sql/sources/<name>/01_databases.sql        <NAME>_DEV_DB and <NAME>_PROD_DB
sql/sources/<name>/02_external_access.sql  network rule + EAI for the API's hosts
sql/sources/<name>/03_secrets.sql          the API-key secret and its grants
```

This directory starts empty. Generate a source rather than writing one by hand:

```bash
make new-source NAME=weather HOST=api.weather.example
make setup-source SOURCE=weather CONFIRM=1
```

## Why these are not in sql/base/

Because they are the opposite of shared. The host list, the integration name and the
secret all belong to one upstream API. Put them in `base/` and `make setup-base` hands
every adopter of this template an integration pointed at somebody else's API, plus a
database named after somebody else's data.

The distinction worth keeping straight: the **objects** are account-level and shared
between environments, since one external access integration serves both `DLT_DEV_ROLE`
and `DLT_LOADER_ROLE`. It is the **definition** that belongs to a source, not the scope.

## Why a generator rather than a template to copy

Adding a source means five names agreeing across four files:

| Name | Lives in |
|---|---|
| `secret:sources.<name>.api_key` | the registry config, and `.dlt/secrets.toml` |
| `SOURCES__<NAME>__API_KEY` | the registry `env_var`, and the container env |
| `DLT_DB.OPS.<NAME>_API_KEY` | the registry `secret`, and `03_secrets.sql` |
| `<NAME>_API_EAI` | the registry `external_access`, and `02_external_access.sql` |
| `<NAME>` | the registry `database`, and `01_databases.sql` |

Get one wrong and the failure arrives late and misattributed: a `KeyError` from inside a
container, or a connection timeout that reads like the API being down. The names are
mechanical, so `tools/new_source.py` owns them.

## What the generator cannot do for you

Three things, all called out as `TODO` in the files it writes:

- **The endpoint path, paginator and merge key.** These cannot be guessed. The stub
  declares one resource with `write_disposition: replace` against a placeholder path,
  because `replace` is the disposition that is safe without a key.
- **The auth shape.** The stub sends a raw key in an `Authorization` header. An API
  wanting `Bearer <key>` needs dlt's `auth: {token: ...}` shorthand instead, which adds
  the prefix.
- **The secret value.** `CREATE SECRET IF NOT EXISTS` writes a placeholder and then pins
  it: re-applying the file does not fix a wrong key, it silently does nothing. Set it
  with the `ALTER SECRET` printed by `make setup-source`.

## Relational sources

`make new-source` scaffolds a **rest_api** source, so its registry stub lands in
`pipelines/api_batch/registries/`. A relational source needs no external access
integration or API-key secret of this shape, and belongs in `db_batch`. Write it by hand
against `pipelines/db_batch/registries/postgres-registry.yml`, and if it needs its own
databases, copy `01_databases.sql` from a generated source and drop the other two files.
