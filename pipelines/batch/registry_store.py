"""Read pipeline specs from the DLT_DB.OPS.PIPELINE_REGISTRY control table.

This is the *table* half of the dual-mode config system. The runner
(pipelines/batch/run.py) picks between this module and models.load_registry()
at runtime: the table is authoritative in Snowflake/SPCS, the YAML is the
fallback for local dev.

The Snowflake connection is shared with the rest of the repo via
pipelines.common.snowflake_session.connect() (OAuth token in SPCS, SNOWFLAKE_*
env vars externally).

The public API mirrors models.Registry so callers are interchangeable:
    get_spec(name)          -> PipelineSpec   (raises RegistryError if missing/disabled)
    get_all(enabled_only)   -> list[PipelineSpec]
    get_by_group(group)     -> list[PipelineSpec]
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from pipelines.batch.models import RegistryError, spec_from_row
from pipelines.common.snowflake_session import connect

if TYPE_CHECKING:
    from pipelines.batch.models import PipelineSpec

_log = logging.getLogger("dlt_pipeline")

# Fully-qualified control table. Schema/db are fixed by the account setup DDL.
REGISTRY_TABLE = "DLT_DB.OPS.PIPELINE_REGISTRY"

# Columns selected from the table; column order is irrelevant since we read by name.
_COLUMNS = (
    "name",
    "source",
    "schedule",
    "dataset_name",
    "write_disposition",
    "pipeline_group",
    "config",
    "enabled",
)


def _fetch(where: str, params: tuple[Any, ...]) -> list[dict[str, Any]]:
    """Run a SELECT against the registry table and return rows as dicts."""
    from snowflake.connector import DictCursor  # noqa: PLC0415

    cols = ", ".join(_COLUMNS)
    sql = f"SELECT {cols} FROM {REGISTRY_TABLE} WHERE {where}"

    conn = connect()
    try:
        cur = conn.cursor(DictCursor)
        try:
            cur.execute(sql, params)
            # DictCursor yields uppercase keys; normalise to lowercase for spec_from_row.
            return [{k.lower(): v for k, v in row.items()} for row in cur.fetchall()]
        finally:
            cur.close()
    finally:
        conn.close()


def get_spec(name: str) -> PipelineSpec:
    """Return the enabled spec named *name*; raise RegistryError if missing/disabled."""
    rows = _fetch("name = %s AND enabled = TRUE", (name,))
    if not rows:
        raise RegistryError(
            f"no enabled pipeline named '{name}' in {REGISTRY_TABLE}"
        )
    return spec_from_row(rows[0])


def get_all(enabled_only: bool = True) -> list[PipelineSpec]:
    """Return every spec in the table (enabled only by default)."""
    where = "enabled = TRUE" if enabled_only else "1 = 1"
    return [spec_from_row(r) for r in _fetch(where, ())]


def get_by_group(group: str, enabled_only: bool = True) -> list[PipelineSpec]:
    """Return all enabled specs in *group* (empty list if none)."""
    where = "pipeline_group = %s"
    if enabled_only:
        where += " AND enabled = TRUE"
    return [spec_from_row(r) for r in _fetch(where, (group,))]
