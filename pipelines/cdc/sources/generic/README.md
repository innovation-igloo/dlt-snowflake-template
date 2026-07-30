# Generic incremental (`generic_incremental`) — Reference (unverified)

Cursor-based incremental polling for the long tail of dlt-supported sources (any SQL
DB via SQLAlchemy, and by extension REST). Rejected by config validation
(`SUPPORTED = False`) until adapted + verified.

## Important: not log-based CDC
- Captures inserts and updates (rows whose cursor advanced); `_cdc_op` is always `"U"`.
- **Does NOT capture deletes** (a poll can't see a removed row); `_deleted` is always `False`.
- Use a log-based source (`mysql_binlog` / `postgres_wal` / `sqlserver_cdc`) when deletes matter.

## Source prerequisites
- A **monotonic cursor column** (e.g. `updated_at`, an autoincrement id, or an LSN-like value).
- A SQLAlchemy URL + the matching DBAPI driver.

## Config keys
`sqlalchemy_url`, `schema`, `table`, `cursor_column`, `poll_seconds`, `batch_limit`, `checkpoint_file`.

## Module layout
- `adapter.py` — `GenericIncrementalAdapter` (imports `sqlalchemy`).
- `config.py` — required-key validation + `SUPPORTED = False`.
