"""Config + validation for the MySQL binlog source (dependency-free).

Kept separate from adapter.py (which imports pymysql / mysql-replication) so the
config loader and unit tests can validate a spec without the `cdc` extra.
"""
from __future__ import annotations

from pipelines.cdc.errors import CDCConfigError

TYPE = "mysql_binlog"
SUPPORTED = True  # the only verified, end-to-end tested CDC source

# primary_key drives the downstream Dynamic Table dedup/merge.
REQUIRED_KEYS = ("host", "user", "password", "schema", "table", "primary_key")


def validate(source: dict, pipeline: str) -> None:
    for key in REQUIRED_KEYS:
        if not source.get(key):
            raise CDCConfigError(
                f"CDC pipeline '{pipeline}': source.{key} is required for {TYPE}"
            )
