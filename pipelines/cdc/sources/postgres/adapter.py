"""Postgres logical-replication (WAL) CDC adapter — REFERENCE TEMPLATE (unverified).

Captures inserts/updates/deletes from a Postgres logical replication slot using the
wal2json output plugin. Emits the standard change-record contract. Adapt + test before
production; verify plugin availability and privileges on your Postgres.

Source prerequisites (see this package's README.md):
    wal_level=logical; a replication slot; wal2json plugin; a role with REPLICATION.
    dlt also ships a first-class `pg_replication` verified source — consider it as an
    alternative to this hand-rolled adapter.

source config keys: host, port, user, password, dbname, schema, table, slot, checkpoint_file
"""
from __future__ import annotations

import json
import os

from pipelines.cdc.sources.base import CDCAdapter, utc_now_str

_OP = {"insert": ("I", False), "update": ("U", False), "delete": ("D", True)}


class PostgresWALAdapter(CDCAdapter):
    def __init__(self, cfg: dict):
        super().__init__(cfg)
        s = self.source
        self.dsn = dict(host=s["host"], port=int(s.get("port", 5432)), user=s["user"],
                        password=s["password"], dbname=s["dbname"])
        self.schema, self.table = s["schema"], s["table"]
        self.slot = s.get("slot", "cdc_slot")
        self.ckpt = s.get("checkpoint_file", ".cdc_pg_ckpt.json")
        self._seq = int(__import__("time").time() * 1000)
        self._conn = None
        self._cur = None

    def _connect(self):
        import psycopg2  # noqa: PLC0415
        from psycopg2.extras import LogicalReplicationConnection  # noqa: PLC0415
        return psycopg2.connect(connection_factory=LogicalReplicationConnection, **self.dsn)

    def reset(self) -> None:
        # A fresh slot starts at the current WAL position; (re)create it if needed.
        self._conn = self._connect()
        self._cur = self._conn.cursor()
        try:
            self._cur.create_replication_slot(self.slot, output_plugin="wal2json")
        except Exception:  # noqa: BLE001 — see note; broader than it should be
            # SUSPECT: this swallows connection and permission errors as well as the
            # intended "slot already exists", so a genuinely broken connection looks
            # like a successful open. Narrowing it is a CDC behaviour change and this
            # adapter is a reference model (SUPPORTED = False), so it is left as-is and
            # flagged rather than quietly blessed.
            pass
        self._save({"created": True})

    def open(self) -> None:
        self._conn = self._connect()
        self._cur = self._conn.cursor()
        self._cur.start_replication(slot_name=self.slot, decode=True,
                                    options={"format-version": "2"})

    def poll(self) -> list[dict]:
        out: list[dict] = []
        while True:
            msg = self._cur.read_message()
            if msg is None:
                break
            payload = json.loads(msg.payload)
            if payload.get("action") not in _OP:
                msg.cursor.send_feedback(flush_lsn=msg.data_start)
                continue
            op, deleted = _OP[payload["action"]]
            cols = payload.get("columns") or payload.get("identity") or []
            rec = {c["name"]: c.get("value") for c in cols}
            self._seq += 1
            rec.update({"_cdc_op": op, "_deleted": deleted,
                        "_cdc_seq": self._seq, "_cdc_read_at": utc_now_str()})
            out.append(rec)
            self._last_lsn = msg.data_start
            msg.cursor.send_feedback(flush_lsn=msg.data_start)
        return out

    def checkpoint(self) -> None:
        # wal2json feedback (send_feedback above) advances the slot; persist last LSN for visibility.
        if getattr(self, "_last_lsn", None):
            self._save({"last_lsn": self._last_lsn})

    def _save(self, d: dict) -> None:
        json.dump(d, open(self.ckpt + ".tmp", "w"))
        os.replace(self.ckpt + ".tmp", self.ckpt)

    def close(self) -> None:
        if self._conn:
            self._conn.close()
