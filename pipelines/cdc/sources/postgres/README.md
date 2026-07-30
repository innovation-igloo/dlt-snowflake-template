# PostgreSQL logical replication (`postgres_wal`) — Reference (unverified)

Log-based CDC from a Postgres logical replication slot via the **wal2json** plugin.
A working skeleton following the change-record contract — adapt and test against your
Postgres before production. Rejected by config validation (`SUPPORTED = False`) until verified.

## Source prerequisites
- `wal_level=logical`; a role with `REPLICATION`.
- A logical replication slot using the **wal2json** output plugin.
- Consider dlt's first-class `pg_replication` verified source as an alternative to this
  hand-rolled adapter.

## Config keys
`host`, `port` (default 5432), `user`, `password`, `dbname`, `schema`, `table`,
`primary_key`, `slot` (default `cdc_slot`), `checkpoint_file`.

## Module layout
- `adapter.py` — `PostgresWALAdapter` (imports `psycopg2`).
- `config.py` — required-key validation + `SUPPORTED = False`.
