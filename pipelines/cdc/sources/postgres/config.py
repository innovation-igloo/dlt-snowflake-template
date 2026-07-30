"""Config + validation for the Postgres WAL source (dependency-free).

REFERENCE adapter (SUPPORTED = False): adapt + verify against your Postgres before use.
"""
from __future__ import annotations

from pipelines.cdc.errors import CDCConfigError

TYPE = "postgres_wal"
SUPPORTED = False

REQUIRED_KEYS = ("host", "user", "password", "dbname", "schema", "table", "primary_key")


def validate(source: dict, pipeline: str) -> None:
    for key in REQUIRED_KEYS:
        if not source.get(key):
            raise CDCConfigError(
                f"CDC pipeline '{pipeline}': source.{key} is required for {TYPE}"
            )
