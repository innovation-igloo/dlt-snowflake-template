"""Durable checkpoint storage for CDC capture position.

A CDC adapter persists its source position (MySQL binlog file+pos, an LSN, etc.)
after each successful append so a restart resumes exactly. Locally that can be a
JSON file, but inside an SPCS container the filesystem is ephemeral — a restart
would lose the position and re-stream (or skip) history. So the backend is chosen
by environment:

  * local / laptop     -> FileCheckpointStore   (JSON file, atomic replace)
  * in-SPCS container  -> SnowflakeCheckpointStore (DLT_DB.OPS.CDC_CHECKPOINTS)

The Snowflake backend reuses pipelines.common.snowflake_session.connect() /
in_spcs() so the connection story (ambient OAuth token in SPCS, env vars
externally) is identical to the batch control-plane reads — no second auth path
to maintain.
"""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from typing import Any

from pipelines.common.snowflake_session import connect, in_spcs

_log = logging.getLogger("dlt_pipeline")

# Control table (created in sql/cdc/). Fully-qualified so the DB default is irrelevant.
CHECKPOINT_TABLE = "DLT_DB.OPS.CDC_CHECKPOINTS"


class CheckpointStore:
    """Interface: persist and restore a small position dict keyed by pipeline name."""

    def load(self, pipeline: str) -> dict[str, Any]:
        raise NotImplementedError

    def save(self, pipeline: str, position: dict[str, Any]) -> None:
        raise NotImplementedError


class FileCheckpointStore(CheckpointStore):
    """JSON file backend (default for local runs). Atomic via os.replace."""

    def __init__(self, path: str):
        self.path = os.path.expanduser(path)

    def load(self, pipeline: str) -> dict[str, Any]:
        if os.path.exists(self.path):
            return json.loads(Path(self.path).read_text())
        return {}

    def save(self, pipeline: str, position: dict[str, Any]) -> None:
        tmp = self.path + ".tmp"
        Path(tmp).write_text(json.dumps(position))
        os.replace(tmp, self.path)


class SnowflakeCheckpointStore(CheckpointStore):
    """DLT_DB.OPS.CDC_CHECKPOINTS backend (used in SPCS; survives restarts)."""

    def load(self, pipeline: str) -> dict[str, Any]:
        conn = connect()
        try:
            cur = conn.cursor()
            try:
                cur.execute(
                    f"SELECT position FROM {CHECKPOINT_TABLE} WHERE pipeline = %s",
                    (pipeline,),
                )
                row = cur.fetchone()
            finally:
                cur.close()
        finally:
            conn.close()

        if not row or row[0] is None:
            return {}
        val = row[0]
        # VARIANT comes back as a JSON string from the connector.
        return json.loads(val) if isinstance(val, str) else dict(val)

    def save(self, pipeline: str, position: dict[str, Any]) -> None:
        conn = connect()
        try:
            cur = conn.cursor()
            try:
                cur.execute(
                    f"""
                    MERGE INTO {CHECKPOINT_TABLE} t
                    USING (SELECT %s AS pipeline, PARSE_JSON(%s) AS position) s
                      ON t.pipeline = s.pipeline
                    WHEN MATCHED THEN
                      UPDATE SET position = s.position, updated_at = CURRENT_TIMESTAMP()
                    WHEN NOT MATCHED THEN
                      INSERT (pipeline, position, updated_at)
                      VALUES (s.pipeline, s.position, CURRENT_TIMESTAMP())
                    """,
                    (pipeline, json.dumps(position)),
                )
            finally:
                cur.close()
        finally:
            conn.close()


def get_checkpoint_store(pipeline: str, local_path: str) -> CheckpointStore:
    """Return the Snowflake table store in SPCS, else a local JSON file store."""
    if in_spcs():
        _log.info("cdc checkpoint backend: %s (SPCS)", CHECKPOINT_TABLE)
        return SnowflakeCheckpointStore()
    _log.info("cdc checkpoint backend: file %s", local_path)
    return FileCheckpointStore(local_path)
