"""Generic incremental adapter — REFERENCE TEMPLATE (unverified).

Catch-all for the long tail of sources dlt supports (any SQL database via SQLAlchemy,
and by extension REST APIs). Polls rows WHERE <cursor_column> > last_value and emits the
contract as UPSERTS.

IMPORTANT: this is NOT log-based CDC — it is cursor-based incremental polling.
    * Captures inserts and updates (rows whose cursor advanced). _cdc_op is always "U".
    * Does NOT capture deletes (a poll can't see a row that's gone). _deleted is always False.
Use a log-based adapter (mysql_binlog / postgres_wal / sqlserver_cdc) when deletes matter.

source config keys:
    sqlalchemy_url, schema, table, cursor_column, poll_seconds, batch_limit, checkpoint_file
"""
from __future__ import annotations

import json
import os
import time

from pipelines.cdc.sources.base import CDCAdapter, utc_now_str


class GenericIncrementalAdapter(CDCAdapter):
    def __init__(self, cfg: dict):
        super().__init__(cfg)
        s = self.source
        self.url = s["sqlalchemy_url"]
        self.table = f"{s['schema']}.{s['table']}" if s.get("schema") else s["table"]
        self.cursor_col = s["cursor_column"]
        self.poll_seconds = float(s.get("poll_seconds", 2.0))
        self.batch_limit = int(s.get("batch_limit", 10000))
        self.ckpt = s.get("checkpoint_file", ".cdc_incremental_ckpt.json")
        self._seq = int(time.time() * 1000)
        self._last = self._load().get("last_value")
        self._engine = None

    def _connect(self):
        from sqlalchemy import create_engine  # noqa: PLC0415
        return create_engine(self.url)

    def reset(self) -> None:
        self._engine = self._connect()
        from sqlalchemy import text  # noqa: PLC0415
        with self._engine.connect() as c:
            self._last = c.execute(text(f"SELECT MAX({self.cursor_col}) FROM {self.table}")).scalar()
        self._save()

    def open(self) -> None:
        self._engine = self._connect()

    def poll(self) -> list[dict]:
        from sqlalchemy import text  # noqa: PLC0415
        where = f"WHERE {self.cursor_col} > :last" if self._last is not None else ""
        q = (f"SELECT * FROM {self.table} {where} "
             f"ORDER BY {self.cursor_col} ASC LIMIT {self.batch_limit}")
        out: list[dict] = []
        with self._engine.connect() as c:
            rows = c.execute(text(q), {"last": self._last} if self._last is not None else {}).mappings().all()
        if not rows:
            time.sleep(self.poll_seconds)
            return out
        for m in rows:
            rec = {k: (v.isoformat(sep=" ") if hasattr(v, "isoformat") else v) for k, v in dict(m).items()}
            self._seq += 1
            rec.update({"_cdc_op": "U", "_deleted": False,
                        "_cdc_seq": self._seq, "_cdc_read_at": utc_now_str()})
            out.append(rec)
            self._last = m[self.cursor_col]
        return out

    def checkpoint(self) -> None:
        self._save()

    def _load(self) -> dict:
        return json.load(open(self.ckpt)) if os.path.exists(self.ckpt) else {}

    def _save(self) -> None:
        json.dump({"last_value": self._last}, open(self.ckpt + ".tmp", "w"), default=str)
        os.replace(self.ckpt + ".tmp", self.ckpt)

    def close(self) -> None:
        if self._engine:
            self._engine.dispose()
