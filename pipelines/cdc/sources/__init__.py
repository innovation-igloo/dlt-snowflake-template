"""CDC source registry + dispatch.

Each source is a self-contained package under this directory:

    pipelines/cdc/sources/<source>/
        adapter.py   # the capture adapter class (imports drivers — heavy)
        config.py    # TYPE, SUPPORTED, REQUIRED_KEYS, validate() — dependency-free
        README.md    # source-specific prerequisites

This module wires them together. It is deliberately import-light: the `config`
modules (no third-party deps) are imported for validation, while the `adapter`
modules (which import pymysql / psycopg2 / pyodbc / sqlalchemy) are imported
lazily in get_adapter() — so cdc_config and the unit tests import cleanly without
the `cdc` extra installed.

Add a source = add a `sources/<name>/` package and one entry in _SOURCES.
"""
from __future__ import annotations

import importlib
from typing import TYPE_CHECKING

from pipelines.cdc.errors import CDCConfigError

if TYPE_CHECKING:
    from pipelines.cdc.cdc_config import CDCSpec
    from pipelines.cdc.sources.base import CDCAdapter

# type -> (adapter module, adapter class, config module)
_SOURCES: dict[str, tuple[str, str, str]] = {
    "mysql_binlog": (
        "pipelines.cdc.sources.mysql.adapter", "MySQLBinlogAdapter",
        "pipelines.cdc.sources.mysql.config",
    ),
    "postgres_wal": (
        "pipelines.cdc.sources.postgres.adapter", "PostgresWALAdapter",
        "pipelines.cdc.sources.postgres.config",
    ),
    "sqlserver_cdc": (
        "pipelines.cdc.sources.sqlserver.adapter", "SQLServerCDCAdapter",
        "pipelines.cdc.sources.sqlserver.config",
    ),
    "generic_incremental": (
        "pipelines.cdc.sources.generic.adapter", "GenericIncrementalAdapter",
        "pipelines.cdc.sources.generic.config",
    ),
}


def known_types() -> tuple[str, ...]:
    return tuple(_SOURCES)


def is_known(source_type: str) -> bool:
    return source_type in _SOURCES


def _config_module(source_type: str):  # noqa: ANN202
    return importlib.import_module(_SOURCES[source_type][2])


def is_supported(source_type: str) -> bool:
    """True only for verified, wired sources (currently just mysql_binlog)."""
    return is_known(source_type) and bool(getattr(_config_module(source_type), "SUPPORTED", False))


def ensure_supported(source_type: str, pipeline: str) -> None:
    """Raise a clear error if the source type is unknown or a reference-only adapter."""
    if not is_known(source_type):
        raise CDCConfigError(
            f"CDC pipeline '{pipeline}': source.type '{source_type}' is unknown "
            f"(known: {', '.join(known_types())})"
        )
    if not is_supported(source_type):
        raise CDCConfigError(
            f"CDC pipeline '{pipeline}': source.type '{source_type}' is a REFERENCE "
            f"adapter (unverified) and is not supported by this integration. Only verified "
            f"sources may run — see pipelines/cdc/sources/{source_type.split('_')[0]}/README.md."
        )


def validate_source(spec: CDCSpec) -> None:
    """Delegate source-specific required-key validation to the source's config module."""
    _config_module(spec.source_type).validate(spec.source, spec.name)


def get_adapter(cfg: dict) -> CDCAdapter:
    """Instantiate the adapter for cfg['source']['type'] (imports drivers lazily)."""
    source_type = cfg["source"]["type"]
    if not is_known(source_type):
        raise CDCConfigError(
            f"unknown source.type '{source_type}' (known: {', '.join(known_types())})"
        )
    module_path, class_name, _ = _SOURCES[source_type]
    module = importlib.import_module(module_path)
    return getattr(module, class_name)(cfg)
