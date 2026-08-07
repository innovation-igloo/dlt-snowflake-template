"""Relational sources: builds dlt sources for the `sql_database` flow.

WHAT THIS PACKAGE OWNS
    Two things, and deliberately nothing else:
        SUPPORTED_SOURCES   the source types it claims
        build_source(spec)  a dlt source object built from a registry entry

    Everything else (secrets, execution, run recording, registry selection, the CLI)
    lives in pipelines.common.runner. This package must never import from a sibling
    runner package.

USAGE
    Normally you do not call this module directly. `pipelines/run.py` is the entry
    point and dispatches by source type:

        python -m pipelines.run <name>

    The package-scoped CLI below reads only this package's registries/ directory:

        python -m pipelines.db_batch.run --list

DEPENDENCIES
    This is the flow that needs database drivers. sqlalchemy and connectorx are core
    dependencies, but the DBAPI driver is per engine and lives in an extra:
        postgres -> psycopg2-binary      mssql  -> pyodbc
        mysql    -> pymysql              oracle -> oracledb
    Install with `make install EXTRAS="dev postgres"`. The SPCS image installs the lot.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from pipelines.common.models import PipelineSpec
from pipelines.common.runner import cli, resolve_secrets

# Source types this package claims. tests/test_packages.py asserts that the packages'
# sets partition models.ALL_SOURCES exactly.
SUPPORTED_SOURCES: tuple[str, ...] = ("sql_database",)

# Resolved relative to this file so the loader works from any working directory.
REGISTRY_DIR: Path = Path(__file__).with_name("registries")


def build_source(spec: PipelineSpec) -> Any:
    """Construct a dlt source object from a registry entry, dispatching on `source`.

    The dlt import is deferred into the branch so importing this module costs nothing.
    That matters because the dispatcher imports every runner package to ask which
    sources it claims, and sql_database pulls in sqlalchemy and a driver.
    """
    cfg: dict[str, Any] = resolve_secrets(spec.config)

    if spec.source == "sql_database":
        from dlt.sources.sql_database import sql_database  # noqa: PLC0415

        return sql_database(
            credentials=cfg.get("credentials"),
            schema=cfg.get("schema"),
            table_names=cfg.get("table_names"),
            backend=cfg.get("backend", "sqlalchemy"),
        )

    # validate() guards this; this branch is a defensive fallback.
    raise ValueError(f"unhandled source type: {spec.source!r}")


def main(argv: list[str] | None = None) -> int:
    return cli(
        prog="pipelines.db_batch.run",
        description="Run relational dlt pipelines declared in db_batch/registries/.",
        build_source=build_source,
        registry_path=REGISTRY_DIR,
        supported=SUPPORTED_SOURCES,
        argv=argv,
    )


if __name__ == "__main__":
    raise SystemExit(main())
