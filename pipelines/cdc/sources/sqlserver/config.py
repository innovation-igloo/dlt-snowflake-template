"""Config + validation for the SQL Server CDC source (dependency-free).

REFERENCE adapter (SUPPORTED = False): adapt + verify before use.
"""
from __future__ import annotations

from pipelines.cdc.errors import CDCConfigError

TYPE = "sqlserver_cdc"
SUPPORTED = False

REQUIRED_KEYS = ("host", "user", "password", "database", "schema", "table", "primary_key")


def validate(source: dict, pipeline: str) -> None:
    for key in REQUIRED_KEYS:
        if not source.get(key):
            raise CDCConfigError(
                f"CDC pipeline '{pipeline}': source.{key} is required for {TYPE}"
            )
