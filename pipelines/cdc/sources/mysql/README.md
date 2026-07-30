# MySQL / RDS / Aurora binlog CDC (`mysql_binlog`) — Verified

Log-based CDC from the MySQL binary log. Captures inserts, updates, **and deletes**;
resumes exactly on binlog file + position.

## Source prerequisites
- `binlog_format=ROW`, `binlog_row_image=FULL`, `binlog_row_metadata=FULL`.
- Binary logging enabled. On **RDS**: backup retention >= 1 day, and set the params via a
  **custom parameter group** + reboot (RDS master users can't `SET GLOBAL`).
- A user with `REPLICATION SLAVE, REPLICATION CLIENT` (+ `SELECT` for any snapshot).
- Each captured table needs a **primary key** (drives the Dynamic Table dedup/merge).
- **Aurora**: point at a **writer** instance (readers keep no binlog).

## Config keys (`source:` block in `pipelines/cdc/config/registry.yml`)
| key | required | notes |
|-----|----------|-------|
| `type` | yes | `mysql_binlog` |
| `host`, `user`, `password` | yes | `password` via `${ENV}` reference |
| `schema`, `table` | yes | the captured table |
| `primary_key` | yes | list or string |
| `port` | no | default 3306 |
| `server_id` | no | unique across replicas (default 43790055) |
| `checkpoint_file` | no | local-file backend only; SPCS uses `DLT_DB.OPS.CDC_CHECKPOINTS` |

## Module layout
- `adapter.py` — `MySQLBinlogAdapter` (imports `pymysql`, `mysql-replication`).
- `config.py` — required-key validation + `SUPPORTED = True` (dependency-free).
