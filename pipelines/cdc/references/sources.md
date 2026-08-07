# Source Support Matrix

The Snowpipe Streaming write path (writer + landing table + Dynamic Table) is **identical for
every source**. Only the capture adapter differs. Each adapter emits the standard change-record
contract:

```
{ <business cols...>, "_cdc_op":"I|U|D", "_deleted":bool, "_cdc_seq":<int>, "_cdc_read_at":<utc str> }
```

## Matrix

| Source | Adapter (`source.type`) | Mechanism | Deletes? | Status |
|--------|-------------------------|-----------|----------|--------|
| MySQL / RDS / Aurora | `mysql_binlog` | Binary log (row events) | ✅ | **Verified** |
| PostgreSQL | `postgres_wal` | Logical replication (wal2json) | ✅ | Reference (unverified) |
| SQL Server | `sqlserver_cdc` | Native CDC change tables | ✅ | Reference (unverified) |
| Any SQL DB / REST / SaaS | `generic_incremental` | Cursor polling (`WHERE cursor > last`) | ❌ upsert-only | Reference (unverified) |

> "Reference" adapters are working skeletons following the contract; adapt and test them against your
> environment before production. Only `mysql_binlog` has been validated end-to-end.

## Per-source prerequisites

### MySQL / RDS / Aurora (verified)
- `binlog_format=ROW`, `binlog_row_image=FULL`, `binlog_row_metadata=FULL`.
- Binary logging enabled (on RDS: backup retention ≥ 1; set the params via a **custom parameter
  group** + reboot — RDS master users can't `SET GLOBAL`).
- A user with `REPLICATION SLAVE, REPLICATION CLIENT` (+ `SELECT` for any snapshot).
- Each table needs a **primary key** for downstream dedup/merge.
- Aurora: a **writer** instance (readers keep no binlog).

### PostgreSQL (reference)
- `wal_level=logical`; a role with `REPLICATION`.
- A logical replication slot using the **wal2json** output plugin.
- Consider dlt's first-class `pg_replication` verified source as an alternative to the hand-rolled adapter.

### SQL Server (reference)
- `EXEC sys.sp_cdc_enable_db;` then `sys.sp_cdc_enable_table` on the target table.
- A login with `SELECT` on the capture instance and `EXECUTE` on the `cdc.*` functions.
- ODBC Driver 18 for SQL Server + `pyodbc`.

### Generic incremental (reference)
- A **monotonic cursor column** (e.g. `updated_at`, an autoincrement id, or an LSN-like value).
- A SQLAlchemy URL + the matching DBAPI driver.
- **No delete capture** — cursor polling can't observe removed rows. Use a log-based adapter when
  deletes matter. This adapter is the bridge for the long tail of dlt-supported sources where
  near-real-time upserts are acceptable.

## Adding a new source

Each source is a self-contained package under `pipelines/cdc/sources/`:

1. Create `pipelines/cdc/sources/<name>/` with:
   - `adapter.py` — a class implementing `open / reset / poll / checkpoint / close`
     (see `pipelines/cdc/sources/base.py` and `pipelines/cdc/sources/mysql/adapter.py`).
   - `config.py` — `TYPE`, `SUPPORTED`, `REQUIRED_KEYS`, and a `validate(source, pipeline)`
     function (dependency-free, so config loads without the driver installed).
   - `README.md` — the source-specific prerequisites.
2. `poll()` returns a list of contract dicts (business columns + the 4 `_cdc_*` fields) and advances
   the source position in memory; `checkpoint()` persists that position for exact resume.
3. Register the type in `sources/__init__.py`'s `_SOURCES` map (adapter module + class + config module).
4. Everything downstream (writer, landing table, Dynamic Table) is unchanged.
