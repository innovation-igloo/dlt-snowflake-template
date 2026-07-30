"""MySQL / RDS / Aurora binlog CDC adapter — VERIFIED.

Reads the MySQL binary log with python-mysql-replication and emits the change-record
contract. Captures inserts, updates, and deletes. Resumes on binlog file+position.

Source requirements: binlog_format=ROW, binlog_row_image=FULL, a user with
REPLICATION SLAVE, REPLICATION CLIENT (see this package's README.md).

source config keys:
    host, port, user, password, schema, table, server_id (unique), checkpoint_file
"""
from __future__ import annotations

import pymysql
from pymysqlreplication import BinLogStreamReader
from pymysqlreplication.row_event import (
    DeleteRowsEvent, UpdateRowsEvent, WriteRowsEvent,
)

from pipelines.cdc.checkpoint_store import get_checkpoint_store
from pipelines.cdc.sources.base import CDCAdapter, utc_now_str


class MySQLBinlogAdapter(CDCAdapter):
    def __init__(self, cfg: dict):
        super().__init__(cfg)
        s = self.source
        self.conn_settings = {"host": s["host"], "port": int(s.get("port", 3306)),
                              "user": s["user"], "passwd": s["password"]}
        self.schema = s["schema"]
        self.table = s["table"]
        self.server_id = int(s.get("server_id", 43790055))
        # Durable position: local JSON file by default, Snowflake table in SPCS.
        # Keyed by the CDC pipeline name (falls back to the table name).
        self.pipeline = cfg.get("pipeline_name") or self.table
        self.store = get_checkpoint_store(
            self.pipeline, s.get("checkpoint_file", ".cdc_mysql_ckpt.json")
        )
        self._seq = int(__import__("time").time() * 1000)
        self._stream = None
        self._pos = self.store.load(self.pipeline)

    def _master_pos(self) -> tuple[str, int]:
        c = pymysql.connect(host=self.conn_settings["host"], port=self.conn_settings["port"],
                            user=self.conn_settings["user"], passwd=self.conn_settings["passwd"],
                            connect_timeout=10)
        try:
            cur = c.cursor()
            cur.execute("SHOW MASTER STATUS")
            f, p = cur.fetchone()[:2]
            return f, int(p)
        finally:
            c.close()

    def reset(self) -> None:
        f, p = self._master_pos()
        self._pos = {"file": f, "pos": p}
        self.checkpoint()

    def open(self) -> None:
        if not self._pos:
            f, p = self._master_pos()
            self._pos = {"file": f, "pos": p}
        self._stream = BinLogStreamReader(
            connection_settings=self.conn_settings, server_id=self.server_id,
            resume_stream=True, blocking=False,
            log_file=self._pos.get("file"), log_pos=self._pos.get("pos"),
            only_schemas=[self.schema], only_tables=[self.table],
            only_events=[WriteRowsEvent, UpdateRowsEvent, DeleteRowsEvent],
        )

    def poll(self) -> list[dict]:
        out: list[dict] = []
        while True:
            ev = self._stream.fetchone()
            if ev is None:
                break
            for r in ev.rows:
                if isinstance(ev, DeleteRowsEvent):
                    rec, deleted, op = dict(r["values"]), True, "D"
                elif isinstance(ev, UpdateRowsEvent):
                    rec, deleted, op = dict(r["after_values"]), False, "U"
                else:
                    rec, deleted, op = dict(r["values"]), False, "I"
                rec = {k: (v.isoformat(sep=" ") if hasattr(v, "isoformat") else v)
                       for k, v in rec.items()}
                self._seq += 1
                rec.update({"_cdc_op": op, "_deleted": deleted,
                            "_cdc_seq": self._seq, "_cdc_read_at": utc_now_str()})
                out.append(rec)
            self._pos = {"file": self._stream.log_file, "pos": self._stream.log_pos}
        return out

    def checkpoint(self) -> None:
        self.store.save(self.pipeline, self._pos)

    def close(self) -> None:
        if self._stream:
            self._stream.close()
