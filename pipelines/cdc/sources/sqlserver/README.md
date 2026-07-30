# SQL Server native CDC (`sqlserver_cdc`) — Reference (unverified)

Polls SQL Server's native CDC change tables since the last processed LSN. A working
skeleton following the change-record contract — adapt and test before production.
Rejected by config validation (`SUPPORTED = False`) until verified.

## Source prerequisites
- `EXEC sys.sp_cdc_enable_db;` then `sys.sp_cdc_enable_table` on the target table.
- A login with `SELECT` on the capture instance and `EXECUTE` on the `cdc.*` functions.
- ODBC Driver 18 for SQL Server + `pyodbc`.

## Config keys
`host`, `port` (default 1433), `user`, `password`, `database`, `schema`, `table`,
`primary_key`, `capture_instance` (default `<schema>_<table>`), `poll_seconds`, `checkpoint_file`.

## Module layout
- `adapter.py` — `SQLServerCDCAdapter` (imports `pyodbc`).
- `config.py` — required-key validation + `SUPPORTED = False`.
