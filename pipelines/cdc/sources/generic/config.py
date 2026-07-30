"""Config + validation for the generic incremental source (dependency-free).

REFERENCE adapter (SUPPORTED = False): cursor-based polling, no delete capture.
"""
from __future__ import annotations

from pipelines.cdc.errors import CDCConfigError

TYPE = "generic_incremental"
SUPPORTED = False

REQUIRED_KEYS = ("sqlalchemy_url", "table", "cursor_column")


def validate(source: dict, pipeline: str) -> None:
    for key in REQUIRED_KEYS:
        if not source.get(key):
            raise CDCConfigError(
                f"CDC pipeline '{pipeline}': source.{key} is required for {TYPE}"
            )
