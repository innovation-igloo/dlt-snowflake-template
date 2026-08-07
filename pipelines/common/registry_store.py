"""Read pipeline specs from the DLT_DB.OPS.PIPELINE_REGISTRY control table.

This is the *table* half of the dual-mode config system. `pipelines/common/runner.py`
picks between this module and models.load_registry() at runtime: the table is
authoritative in Snowflake/SPCS, the YAML is the fallback for local dev.

ONE TABLE, SEVERAL RUNNER PACKAGES
    Every package syncs into this one table, so a read has to say which source types the
    caller can actually run. The `supported` argument does that, and the two access
    patterns are deliberately asymmetric:

        get_all / get_by_group   FILTER out rows this package cannot build
        get_spec                 RAISE if the named pipeline is not this package's

    Filtering is right for a sweep: `--all` from api_batch means "every pipeline I can
    run", and erroring on a db_batch row would make the shared table unusable. Raising
    is right for a name, because asking a package by name for a pipeline it does not own
    is a mistake, and returning nothing would look like the pipeline did not exist.

    The cross-package dispatcher passes supported=None and therefore sees everything.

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

from pipelines.common.models import RegistryError, spec_from_row
from pipelines.common.snowflake_session import connect

if TYPE_CHECKING:
    from pipelines.common.models import PipelineSpec

_log = logging.getLogger("dlt_pipeline")

# Fully-qualified control table. Schema/db are fixed by the account setup DDL.
REGISTRY_TABLE = "DLT_DB.OPS.PIPELINE_REGISTRY"

# Columns selected from the table; column order is irrelevant since we read by name.
_COLUMNS = (
    "name",
    "source",
    "schedule",
    "target_database",
    "dataset_name",
    "write_disposition",
    "pipeline_group",
    "config",
    "secret",
    "env_var",
    "external_access",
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


def _specs(
    rows: list[dict[str, Any]], supported: tuple[str, ...] | None
) -> list[PipelineSpec]:
    """Convert rows to specs, skipping any whose source this caller cannot build.

    The skip is silent by design: the table is shared across runner packages, so a row
    for another package is expected rather than exceptional. It is logged at debug so a
    pipeline that has quietly gone missing from `--list` is still traceable.
    """
    specs: list[PipelineSpec] = []
    for row in rows:
        source = row.get("source")
        if supported is not None and source not in supported:
            _log.debug(
                "skipping pipeline '%s': source '%s' belongs to another runner package",
                row.get("name"),
                source,
            )
            continue
        specs.append(spec_from_row(row, supported))
    return specs


def get_spec(name: str, supported: tuple[str, ...] | None = None) -> PipelineSpec:
    """Return the enabled spec named *name*; raise RegistryError if missing/disabled.

    Raises rather than filters when the pipeline exists but belongs to another package,
    because spec_from_row validates against *supported*. Asking by name for something
    you cannot run is a mistake worth reporting, not a zero-row result.
    """
    rows = _fetch("name = %s AND enabled = TRUE", (name,))
    if not rows:
        raise RegistryError(
            f"no enabled pipeline named '{name}' in {REGISTRY_TABLE}"
        )
    return spec_from_row(rows[0], supported)


def get_all(
    enabled_only: bool = True, supported: tuple[str, ...] | None = None
) -> list[PipelineSpec]:
    """Return every spec this caller can build (enabled only by default)."""
    where = "enabled = TRUE" if enabled_only else "1 = 1"
    return _specs(_fetch(where, ()), supported)


def get_by_group(
    group: str, enabled_only: bool = True, supported: tuple[str, ...] | None = None
) -> list[PipelineSpec]:
    """Return all enabled specs in *group* that this caller can build."""
    where = "pipeline_group = %s"
    if enabled_only:
        where += " AND enabled = TRUE"
    return _specs(_fetch(where, (group,)), supported)
