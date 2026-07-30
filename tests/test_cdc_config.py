"""Unit tests for the CDC config layer (pipelines/cdc/cdc_config).

Pure Python — no Snowflake, no Snowpipe Streaming SDK, no network. Only pyyaml is
required (pulled in via cdc_config). Mirrors tests/test_registry_config.py in style.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).parent.parent.resolve()
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

pytest.importorskip("yaml")

from pipelines.cdc.cdc_config import (  # noqa: E402
    CDCConfigError,
    CDCSpec,
    load_cdc_registry,
)


def _valid_spec(**overrides) -> CDCSpec:
    kwargs = {
        "name": "orders_cdc",
        "source": {
            "type": "mysql_binlog",
            "host": "h", "user": "u", "password": "p",
            "schema": "s", "table": "orders", "primary_key": ["id"],
        },
        "snowflake": {
            "account": "A", "user": "CDC_LOADER", "role": "CDC_ROLE",
            "database": "DB", "schema": "SC",
            "landing_table": "ORDERS_CDC_STREAM", "pipe": "ORDERS_CDC_PIPE",
            "current_table": "ORDERS_CDC_CURRENT",
            "private_key_path": "~/.snowflake/keys/cdc.p8",
        },
        "streaming": {"channel": "cdc_ch", "flush_interval_s": 1.0},
        "dynamic_table": {"target_lag": "1 minute", "warehouse": "DLT_WH"},
    }
    kwargs.update(overrides)
    return CDCSpec(**kwargs)


# ---------------------------------------------------------------------------
# CDCSpec.validate
# ---------------------------------------------------------------------------


def test_valid_mysql_spec_validates() -> None:
    spec = _valid_spec()
    spec.validate()  # no raise
    assert spec.source_type == "mysql_binlog"
    assert spec.primary_key == ["id"]
    assert spec.pipe == "ORDERS_CDC_PIPE"


def test_primary_key_string_is_normalised_to_list() -> None:
    spec = _valid_spec(source={**_valid_spec().source, "primary_key": "id"})
    assert spec.primary_key == ["id"]


def test_reference_adapter_rejected() -> None:
    spec = _valid_spec(source={"type": "postgres_wal"})
    with pytest.raises(CDCConfigError, match="REFERENCE adapter"):
        spec.validate()


def test_unknown_source_type_rejected() -> None:
    spec = _valid_spec(source={"type": "mongo_cdc"})
    with pytest.raises(CDCConfigError, match="unknown"):
        spec.validate()


def test_reserved_pipe_suffix_rejected() -> None:
    sf = {**_valid_spec().snowflake, "pipe": "ORDERS-STREAMING"}
    with pytest.raises(CDCConfigError, match="reserved"):
        _valid_spec(snowflake=sf).validate()


def test_missing_source_key_rejected() -> None:
    src = {k: v for k, v in _valid_spec().source.items() if k != "primary_key"}
    with pytest.raises(CDCConfigError, match="primary_key is required"):
        _valid_spec(source=src).validate()


def test_missing_private_key_rejected() -> None:
    sf = {k: v for k, v in _valid_spec().snowflake.items() if k != "private_key_path"}
    with pytest.raises(CDCConfigError, match="private_key"):
        _valid_spec(snowflake=sf).validate()


def test_private_key_env_satisfies_key_requirement() -> None:
    sf = {k: v for k, v in _valid_spec().snowflake.items() if k != "private_key_path"}
    sf["private_key_env"] = "CDC_PRIVATE_KEY"
    _valid_spec(snowflake=sf).validate()  # no raise


# ---------------------------------------------------------------------------
# load_cdc_registry — file parsing, defaults merge, env expansion
# ---------------------------------------------------------------------------


def test_shipped_registry_loads() -> None:
    reg = load_cdc_registry()
    spec = reg.get("orders_cdc")
    assert spec.source_type == "mysql_binlog"
    # defaults block merged the streaming channel + dynamic_table warehouse.
    assert spec.streaming["channel"] == "cdc_ch"
    assert spec.dynamic_table["warehouse"] == "DLT_WH"


def test_env_expansion_and_defaults_merge(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("TEST_SRC_PW", "s3cr3t")
    yml = tmp_path / "registry.yml"
    yml.write_text(
        """
defaults:
  streaming: {channel: cdc_ch, flush_interval_s: 2.0}
  dynamic_table: {target_lag: "1 minute", warehouse: DLT_WH}
pipelines:
  - name: t1
    source:
      type: mysql_binlog
      host: h
      user: u
      password: ${TEST_SRC_PW}
      schema: s
      table: t
      primary_key: [id]
    snowflake:
      account: A
      user: CDC_LOADER
      role: CDC_ROLE
      database: DB
      schema: SC
      landing_table: L
      pipe: T_CDC_PIPE
      current_table: C
      private_key_env: CDC_PRIVATE_KEY
"""
    )
    reg = load_cdc_registry(yml)
    spec = reg.get("t1")
    assert spec.source["password"] == "s3cr3t"          # ${TEST_SRC_PW} expanded
    assert spec.streaming["flush_interval_s"] == 2.0     # default merged in


def test_duplicate_pipeline_name_rejected(tmp_path) -> None:
    yml = tmp_path / "dup.yml"
    entry = """
  - name: dup
    source: {type: mysql_binlog, host: h, user: u, password: p, schema: s, table: t, primary_key: [id]}
    snowflake: {account: A, user: U, role: R, database: D, schema: S, landing_table: L, pipe: P_CDC_PIPE, current_table: C, private_key_env: K}
"""
    yml.write_text("pipelines:" + entry + entry)
    with pytest.raises(CDCConfigError, match="duplicate"):
        load_cdc_registry(yml)


# ---------------------------------------------------------------------------
# per-source packages (pipelines.cdc.sources) — dispatch + delegated validation
# ---------------------------------------------------------------------------


def test_sources_registry_support_flags() -> None:
    from pipelines.cdc import sources  # noqa: PLC0415

    assert set(sources.known_types()) == {
        "mysql_binlog", "postgres_wal", "sqlserver_cdc", "generic_incremental",
    }
    assert sources.is_supported("mysql_binlog") is True
    assert sources.is_supported("postgres_wal") is False
    assert sources.is_supported("sqlserver_cdc") is False
    assert sources.is_supported("generic_incremental") is False


def test_source_specific_required_key_is_delegated() -> None:
    # Removing a mysql-only required key must be caught by the mysql source's
    # config.validate (proving validation is delegated to the per-source package).
    src = {k: v for k, v in _valid_spec().source.items() if k != "table"}
    with pytest.raises(CDCConfigError, match="table is required for mysql_binlog"):
        _valid_spec(source=src).validate()
