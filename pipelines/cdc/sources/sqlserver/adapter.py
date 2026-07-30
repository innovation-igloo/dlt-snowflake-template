"""SQL Server CDC adapter — REFERENCE TEMPLATE (unverified).

Polls SQL Server's native CDC change tables via cdc.fn_cdc_get_all_changes_* since the
last processed LSN, and emits the standard change-record contract. Adapt + test before
production.

Source prerequisites (see this package's README.md):
    EXEC sys.sp_cdc_enable_db;  and  sys.sp_cdc_enable_table on the target table.
    A login with SELECT on the capture instance + EXECUTE on cdc functions.

source config keys: host, port, user, password, database, schema, table,
                     capture_instance, poll_seconds, checkpoint_file
"""
from __future__ import annotations

import json
import os
import time

from pipelines.cdc.sources.base import CDCAdapter, utc_now_str

# __$operation: 1=delete, 2=insert, 3=update(before), 4=update(after)
_OP = {1: ("D", True), 2: ("I", False), 4: ("U", False)}


class SQLServerCDCAdapter(CDCAdapter):
    def __init__(self, cfg: dict):
        super().__init__(cfg)
        s = self.source
        self.s = s
        self.capture = s.get("capture_instance", f"{s['schema']}_{s['table']}")
        self.poll_seconds = float(s.get("poll_seconds", 1.0))
        self.ckpt = s.get("checkpoint_file", ".cdc_mssql_ckpt.json")
        self._seq = int(time.time() * 1000)
        self._from_lsn = self._load().get("last_lsn")
        self._conn = None

    def _connect(self):
        import pyodbc  # noqa: PLC0415
        s = self.s
        cs = (f"DRIVER={{ODBC Driver 18 for SQL Server}};SERVER={s['host']},{s.get('port',1433)};"
              f"DATABASE={s['database']};UID={s['user']};PWD={s['password']};TrustServerCertificate=yes")
        return pyodbc.connect(cs, autocommit=True)

    def reset(self) -> None:
        self._conn = self._connect()
        cur = self._conn.cursor()
        cur.execute("SELECT sys.fn_cdc_get_max_lsn()")
        self._from_lsn = cur.fetchone()[0]
        self._save()

    def open(self) -> None:
        self._conn = self._connect()
        if self._from_lsn is None:
            self.reset()

    def poll(self) -> list[dict]:
        cur = self._conn.cursor()
        cur.execute("SELECT sys.fn_cdc_get_max_lsn()")
        max_lsn = cur.fetchone()[0]
        if max_lsn is None or max_lsn == self._from_lsn:
            time.sleep(self.poll_seconds)
            return []
        cur.execute("SELECT sys.fn_cdc_increment_lsn(?)", self._from_lsn)
        start = cur.fetchone()[0]
        q = (f"SELECT * FROM cdc.fn_cdc_get_all_changes_{self.capture}(?, ?, 'all')")
        cur.execute(q, start, max_lsn)
        cols = [d[0] for d in cur.description]
        out: list[dict] = []
        for row in cur.fetchall():
            d = dict(zip(cols, row))
            op = _OP.get(d.get("__$operation"))
            if not op:
                continue  # skip update-before rows (3)
            rec = {k: v for k, v in d.items() if not k.startswith("__$")}
            self._seq += 1
            rec.update({"_cdc_op": op[0], "_deleted": op[1],
                        "_cdc_seq": self._seq, "_cdc_read_at": utc_now_str()})
            out.append(rec)
        self._from_lsn = max_lsn
        return out

    def checkpoint(self) -> None:
        self._save()

    def _load(self) -> dict:
        return json.load(open(self.ckpt)) if os.path.exists(self.ckpt) else {}

    def _save(self) -> None:
        json.dump({"last_lsn": self._from_lsn}, open(self.ckpt + ".tmp", "w"), default=str)
        os.replace(self.ckpt + ".tmp", self.ckpt)

    def close(self) -> None:
        if self._conn:
            self._conn.close()
