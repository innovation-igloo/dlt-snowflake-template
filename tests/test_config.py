"""Tests for .dlt/config.toml. No Snowflake, no network.

The settings here are non-obvious enough that someone will eventually tidy them, and two of
them are only correct because of a destination capability. These tests encode the condition
rather than the value, so a move or a copy fails loudly.
"""

from __future__ import annotations

import json
import subprocess
import sys
import tomllib
from pathlib import Path
from textwrap import dedent

import pytest

_ROOT = Path(__file__).parent.parent.resolve()

CONFIG = _ROOT / ".dlt" / "config.toml"


def _config() -> dict:
    return tomllib.loads(CONFIG.read_text())


def test_config_is_valid_toml() -> None:
    assert _config(), "config.toml is empty or unparseable"


def test_dlthub_telemetry_is_disabled() -> None:
    """Nothing should leave the environment, which matters for egress-restricted SPCS."""
    assert _config()["runtime"]["dlthub_telemetry"] is False


def test_query_tagging_is_enabled_and_escapes_its_braces() -> None:
    """dlt fills query_tag with str.format(), so literal JSON braces must be doubled.

    Single braces would make the tag a format placeholder and blow up at load time.
    """
    tag = _config()["destination"]["snowflake"]["query_tag"]
    assert tag.startswith('{{"operation"')
    assert tag.endswith('"}}')
    # Every real placeholder dlt fills, and no others.
    import re  # noqa: PLC0415

    placeholders = set(re.findall(r"(?<!\{)\{(\w+)\}(?!\})", tag))
    assert placeholders == {
        "operation",
        "source",
        "resource",
        "table",
        "load_id",
        "pipeline_name",
    }


def test_normalization_is_off_only_under_the_snowflake_destination() -> None:
    """Scoping is the whole correctness condition; a shared section would be wrong.

    See test_normalization_is_only_safe_where_casefold_uppercases for why.
    """
    config = _config()
    assert config["destination"]["snowflake"]["enable_dataset_name_normalization"] is False

    # Not set anywhere that would apply to every destination.
    assert "enable_dataset_name_normalization" not in config.get("runtime", {})
    assert "enable_dataset_name_normalization" not in config
    for name, section in config.get("destination", {}).items():
        if name == "snowflake":
            continue
        assert "enable_dataset_name_normalization" not in section, (
            f"normalization disabled for '{name}'; verify its casefold_identifier first"
        )


def test_normalization_is_only_safe_where_casefold_uppercases() -> None:
    """The setting is safe for Snowflake and unsafe for DuckDB, for a concrete reason.

    Snowflake's casefold_identifier is str.upper, so dlt's lowercasing is a round trip and
    skipping it changes nothing. DuckDB's is the identity function, so normalization is the
    only thing deciding the schema name and disabling it would relocate the data.

    Asserted against dlt itself rather than trusted, because it is a property of the
    destination that could change on an upgrade.
    """
    dlt = pytest.importorskip("dlt")

    snowflake_fold = dlt.destinations.snowflake().capabilities().casefold_identifier
    assert snowflake_fold("raw_sample") == "RAW_SAMPLE", (
        "Snowflake no longer uppercases identifiers; "
        "enable_dataset_name_normalization = false may no longer be safe"
    )

    duckdb_fold = dlt.destinations.duckdb().capabilities().casefold_identifier
    assert duckdb_fold("RAW_Sample") == "RAW_Sample", (
        "DuckDB's casefold changed; re-evaluate whether normalization can be disabled there"
    )


def test_the_setting_actually_reaches_the_snowflake_destination() -> None:
    """A correctly-written setting in the wrong section is silently ignored.

    So assert the resolved configuration, not the file contents.

    RUN IN A SUBPROCESS WITH AN EXPLICIT cwd, and do not simplify this to an in-process
    call. dlt discovers `.dlt/` relative to the working directory and caches the run
    context on first use, so an in-process version is coupled to BOTH the directory
    pytest was invoked from and the order the tests happen to run in. It passed only
    because pytest is normally run from the repo root; from `tests/` it silently
    resolved the library defaults and failed. `monkeypatch.chdir` does not fix it,
    because by then the context is already cached.

    A subprocess is how a real run resolves config, so it is also the honest check.
    """
    pytest.importorskip("dlt")

    program = dedent(
        """
        import json
        import dlt

        def resolved(name):
            d = getattr(dlt.destinations, name)()
            spec = d.spec()._bind_dataset_name(dataset_name="RAW_SAMPLE")
            return d.configuration(spec, accept_partial=True).enable_dataset_name_normalization

        print(json.dumps({n: resolved(n) for n in ("snowflake", "duckdb")}))
        """
    )
    out = subprocess.run(
        [sys.executable, "-c", program],
        cwd=_ROOT,
        capture_output=True,
        text=True,
        check=True,
    )
    resolved = json.loads(out.stdout.strip().splitlines()[-1])

    assert resolved["snowflake"] is False, (
        "enable_dataset_name_normalization did not reach the snowflake destination. "
        "It must sit under [destination.snowflake]; a correct setting in the wrong "
        "section is ignored without warning."
    )
    # DuckDB keeps the default, which is what makes local runs still emit the warning.
    assert resolved["duckdb"] is True


def test_sql_database_backend_block_is_kept_for_db_batch() -> None:
    """A REST-only project would drop this block; the template keeps db_batch.

    So the sql_database backend config stays, along with the drivers it needs.
    """
    text = CONFIG.read_text()
    assert "[sources.sql_database]" in text
    assert "connectorx" in text


def test_retry_knobs_are_documented_as_env_overridable() -> None:
    """config.toml is baked into the image, so tuning it costs a rebuild.

    The RUNTIME__* note is the operationally useful half of that comment.
    """
    text = CONFIG.read_text()
    assert "request_max_attempts" in text
    assert "RUNTIME__" in text
