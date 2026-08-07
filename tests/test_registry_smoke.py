"""Smoke tests for the pipeline registry — no Snowflake, no network required."""
from __future__ import annotations

import sqlite3
from pathlib import Path
from textwrap import dedent

import pytest

# Ensure `import pipelines.*` works when pytest is run from the repo root
# without the package installed in the active environment.
_ROOT = Path(__file__).parent.parent.resolve()

# Guard: skip the entire module when the core runtime deps are absent.
pytest.importorskip("dlt")
pytest.importorskip("duckdb")

import dlt  # noqa: E402  (must follow importorskip)

from pipelines.common.models import (  # noqa: E402
    ALL_SOURCES,
    PipelineSpec,
    RegistryError,
    load_all_registries,
    load_registry,
)


# ---------------------------------------------------------------------------
# Registry unit tests (pure Python — no I/O beyond reading the registry files)
# ---------------------------------------------------------------------------


def test_registry_loads_and_validates() -> None:
    registry = load_all_registries()
    assert len(registry.pipelines) >= 1, "registry must contain at least one pipeline"

    for spec in registry.pipelines:
        assert spec.source in ALL_SOURCES, (
            f"unsupported source '{spec.source}' in pipeline '{spec.name}'"
        )
        assert isinstance(spec.config, dict) and spec.config, (
            f"pipeline '{spec.name}' has an empty config"
        )

    names = [spec.name for spec in registry.pipelines]
    assert len(names) == len(set(names)), "pipeline names must be unique"

    pg = registry.get("pg_public")
    assert pg.dataset_name and isinstance(pg.dataset_name, str), (
        "pg_public.dataset_name must be a non-empty string"
    )


def test_duplicate_names_rejected(tmp_path: Path) -> None:
    registry_file = tmp_path / "registry.yml"
    registry_file.write_text(
        dedent("""\
            defaults:
              destination: snowflake
              dataset_name: RAW
              write_disposition: merge
              load_warehouse: DLT_WH
              compute_pool: DLT_POOL

            pipelines:
              - name: duplicate
                source: sql_database
                config:
                  credentials: "sqlite:///dummy.db"
              - name: duplicate
                source: sql_database
                config:
                  credentials: "sqlite:///dummy.db"
        """)
    )
    with pytest.raises(RegistryError, match="duplicate"):
        load_registry(registry_file)


# ---------------------------------------------------------------------------
# End-to-end smoke: sqlite -> dlt sql_database source -> duckdb destination
# ---------------------------------------------------------------------------


def test_sql_database_smoke_to_duckdb(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Redirect all dlt pipeline state + duckdb output into tmp_path so tests
    # are fully isolated even when run in parallel.
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DLT_DATA_DIR", str(tmp_path))
    # Ensure run_pipeline() (and any dlt-internal collector) targets duckdb, not Snowflake.
    monkeypatch.setenv("DLT_DESTINATION", "duckdb")

    # ── Build a minimal SQLite database with 3 rows ──────────────────────────
    db_path = tmp_path / "smoke.db"
    con = sqlite3.connect(str(db_path))
    con.execute(
        "CREATE TABLE customers "
        "(id INTEGER PRIMARY KEY, name TEXT, updated_at TEXT)"
    )
    con.executemany(
        "INSERT INTO customers VALUES (?, ?, ?)",
        [
            (1, "Alice", "2024-01-01T00:00:00Z"),
            (2, "Bob", "2024-01-02T00:00:00Z"),
            (3, "Carol", "2024-01-03T00:00:00Z"),
        ],
    )
    con.commit()
    con.close()

    # ── Build the spec directly (bypasses registry.yml for isolation) ─────────
    spec = PipelineSpec(
        name="smoke_customers",
        source="sql_database",
        config={
            "credentials": f"sqlite:///{db_path}",
            "table_names": ["customers"],
            "backend": "sqlalchemy",
        },
        dataset_name="raw_smoke",
        write_disposition="append",
    )

    # ── Run the pipeline ──────────────────────────────────────────────────────
    from pipelines.run import build_source  # noqa: PLC0415
    from pipelines.common.runner import run_pipeline  # noqa: PLC0415

    run_pipeline(spec, build_source)

    # ── Assert 3 rows landed in duckdb ───────────────────────────────────────
    # Re-attach to the same pipeline; DLT_DATA_DIR is still set to tmp_path so
    # dlt restores state from disk and opens the same .duckdb file.
    pipeline = dlt.pipeline(
        pipeline_name=spec.name,
        destination="duckdb",
        dataset_name=spec.dataset_name,
    )
    with pipeline.sql_client() as c:
        rows = c.execute_sql("SELECT COUNT(*) FROM customers")
    assert rows[0][0] == 3, f"expected 3 rows, got {rows[0][0]}"


# ---------------------------------------------------------------------------
# rest_api source construction (offline — builds the source, sends no request)
# ---------------------------------------------------------------------------


def test_rest_api_source_builds_offline(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every rest_api pipeline must CONSTRUCT, which is more than a config-shape check.

    Building a rest_api source resolves its auth block, so this fails on a malformed
    `client.auth`, an unresolvable `secret:` reference, or a config key dlt does not
    recognise -- all of which otherwise surface for the first time in a scheduled SPCS
    run, where nobody is watching.

    THE CREDENTIAL IS SET HERE, NOT IN THE CI WORKFLOW. The token has to resolve even
    though no HTTP request is sent, and `.dlt/secrets.toml` is gitignored, so without
    this the test would pass locally and fail in CI. Declaring the dummy in the test
    that needs it keeps that requirement visible; a workflow-level env var is action at
    a distance that breaks anyone running pytest on a fresh clone.
    """
    registry = load_all_registries()
    specs = [s for s in registry.pipelines if s.source == "rest_api"]
    if not specs:
        pytest.skip("no rest_api pipelines in the registry")

    from pipelines.api_batch.run import build_source  # noqa: PLC0415 — after the skip check, so an absent dlt skips instead of erroring at import

    for spec in specs:
        # The env var a Snowflake SECRET would bind to in SPCS. Same path dlt reads
        # from secrets.toml locally, so this exercises the real resolution chain.
        if spec.env_var:
            monkeypatch.setenv(spec.env_var, "ci-dummy-not-a-real-key")

        source = build_source(spec)

        # EVERY SOURCE MUST HAVE ITS OWN SCHEMA NAME. dlt names a source after the
        # function that declares it, so without `name=spec.name` every rest_api
        # pipeline here would build a source called "rest_api" and they would share
        # one stored schema at the destination.
        assert source.name == spec.name, (
            f"{spec.name} built a source named {source.name!r}; "
            "build_source must pass name=spec.name"
        )
        assert list(source.resources), f"{spec.name} declared no resources"
