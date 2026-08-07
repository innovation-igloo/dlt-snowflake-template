"""Tests for tools/new_source.py. No Snowflake, no network, writes only to tmp_path.

The generator's whole job is making five names agree across four files. So the tests are
mostly cross-file consistency checks: it is not enough that each file is well formed, the
registry has to name exactly the objects the SQL creates.
"""

from __future__ import annotations

from pathlib import Path

import pytest

_ROOT = Path(__file__).parent.parent.resolve()

pytest.importorskip("yaml")

import yaml  # noqa: E402

from pipelines.common.models import load_registry  # noqa: E402
from tools.new_source import main  # noqa: E402


def _scaffold(tmp_path: Path, name: str = "weather", host: str = "api.weather.example") -> int:
    return main([name, "--host", host, "--out-dir", str(tmp_path)])


def _paths(tmp_path: Path, name: str = "weather") -> dict[str, Path]:
    return {
        "databases": tmp_path / "sql" / "sources" / name / "01_databases.sql",
        "eai": tmp_path / "sql" / "sources" / name / "02_external_access.sql",
        "secrets": tmp_path / "sql" / "sources" / name / "03_secrets.sql",
        "registry": tmp_path / "pipelines" / "api_batch" / "registries" / f"{name}-registry.yml",
    }


def test_writes_all_four_files(tmp_path: Path) -> None:
    assert _scaffold(tmp_path) == 0
    for label, path in _paths(tmp_path).items():
        assert path.is_file(), f"{label} not written to {path}"


def test_registry_stub_is_valid_and_loadable(tmp_path: Path) -> None:
    """The stub must survive the real loader, not merely parse as YAML.

    A stub that fails validation would send someone debugging the loader on their first
    five minutes with the template.
    """
    _scaffold(tmp_path)
    registry = load_registry(_paths(tmp_path)["registry"], supported=("rest_api", "sample"))
    assert [s.name for s in registry.pipelines] == ["weather_example"]

    spec = registry.pipelines[0]
    assert spec.source == "rest_api"
    assert spec.database == "WEATHER"
    assert spec.group == "weather"
    # No schedule: the stub must not become a production Task before anyone has run it.
    assert spec.schedule is None


def test_the_five_names_agree_across_files(tmp_path: Path) -> None:
    """The generator's actual purpose. Each name must appear on both sides."""
    _scaffold(tmp_path)
    paths = _paths(tmp_path)
    registry = load_registry(paths["registry"], supported=("rest_api",))
    spec = registry.pipelines[0]

    # 1. secret object: registry field <-> CREATE SECRET
    assert spec.secret == "DLT_DB.OPS.WEATHER_API_KEY"
    assert f"CREATE SECRET IF NOT EXISTS {spec.secret}" in paths["secrets"].read_text()

    # 2. env var: registry field <-> the dotted path in the config
    assert spec.env_var == "SOURCES__WEATHER__API_KEY"
    api_key = spec.config["client"]["auth"]["api_key"]
    assert api_key == "secret:sources.weather.api_key"
    # The transform dlt applies: uppercase, dots to double underscores.
    derived = "SOURCES__" + api_key.removeprefix("secret:sources.").upper().replace(".", "__")
    assert derived == spec.env_var

    # 3. external access integration: registry field <-> CREATE ... INTEGRATION
    assert spec.external_access == "WEATHER_API_EAI"
    eai = paths["eai"].read_text()
    assert f"CREATE OR REPLACE EXTERNAL ACCESS INTEGRATION {spec.external_access}" in eai

    # 4. database stem: registry field <-> CREATE DATABASE
    databases = paths["databases"].read_text()
    assert f"CREATE DATABASE IF NOT EXISTS {spec.database}_DEV_DB" in databases
    assert f"CREATE DATABASE IF NOT EXISTS {spec.database}_PROD_DB" in databases

    # 5. host: --host <-> both the network rule and the client base_url
    assert "'api.weather.example:443'" in eai
    assert spec.config["client"]["base_url"] == "https://api.weather.example/"


def test_secret_placeholder_is_not_key_shaped(tmp_path: Path) -> None:
    """A plausible-looking dummy fails at the API with a 401.

    That reads like an expired credential rather than an unset one, which is a much longer
    debugging session. The placeholder must be obviously unset, and the required ALTER
    must sit next to it.
    """
    _scaffold(tmp_path)
    secrets = _paths(tmp_path)["secrets"].read_text()
    assert "UNSET-RUN-THE-ALTER-BELOW" in secrets
    assert "ALTER SECRET DLT_DB.OPS.WEATHER_API_KEY SET SECRET_STRING" in secrets


def test_secret_grants_include_read_not_just_usage(tmp_path: Path) -> None:
    """Mounting a secret into a container READS it. USAGE alone fails at job time."""
    _scaffold(tmp_path)
    secrets = _paths(tmp_path)["secrets"].read_text()
    for role in ("DLT_DEV_ROLE", "DLT_LOADER_ROLE"):
        assert f"GRANT READ  ON SECRET DLT_DB.OPS.WEATHER_API_KEY TO ROLE {role};" in secrets
        assert f"GRANT USAGE ON SECRET DLT_DB.OPS.WEATHER_API_KEY TO ROLE {role};" in secrets


def test_eai_value_list_includes_the_port(tmp_path: Path) -> None:
    """A bare hostname is not enough; a missing port reads as the API being down."""
    _scaffold(tmp_path)
    assert "VALUE_LIST = ('api.weather.example:443')" in _paths(tmp_path)["eai"].read_text()


def test_dev_and_prod_grants_do_not_cross(tmp_path: Path) -> None:
    """The dev/prod boundary must be a missing grant, not a naming convention."""
    _scaffold(tmp_path)
    databases = _paths(tmp_path)["databases"].read_text()
    for line in databases.splitlines():
        if not line.strip().startswith("GRANT"):
            continue
        if "WEATHER_PROD_DB" in line:
            assert "DLT_DEV_ROLE" not in line, f"dev role granted on prod: {line}"
        if "WEATHER_DEV_DB" in line:
            assert "DLT_LOADER_ROLE" not in line, f"loader role granted on dev: {line}"


def test_existing_files_are_never_clobbered(tmp_path: Path) -> None:
    _scaffold(tmp_path)
    registry = _paths(tmp_path)["registry"]
    registry.write_text("# hand-edited\n")

    _scaffold(tmp_path)
    assert registry.read_text() == "# hand-edited\n"

    # --force is the explicit opt-in.
    main(["weather", "--host", "api.weather.example", "--out-dir", str(tmp_path), "--force"])
    assert registry.read_text() != "# hand-edited\n"


@pytest.mark.parametrize("bad", ["9weather", "my-source", "has space", "", "UPPER"])
def test_invalid_source_names_are_rejected(tmp_path: Path, bad: str) -> None:
    """The name becomes a database prefix and a SQL identifier."""
    if bad == "UPPER":
        # Uppercase is accepted and normalised rather than rejected.
        assert _scaffold(tmp_path, name=bad) == 0
        assert (tmp_path / "sql" / "sources" / "upper").is_dir()
        return
    with pytest.raises(SystemExit):
        _scaffold(tmp_path, name=bad)


def test_yaml_anchor_is_resolved_by_the_parser(tmp_path: Path) -> None:
    """The stub uses an anchor for the client block; the loader must see it expanded."""
    _scaffold(tmp_path)
    raw = yaml.safe_load(_paths(tmp_path)["registry"].read_text())
    # `anchors:` is a holding pen the loader ignores; only defaults/pipelines are read.
    assert set(raw) >= {"anchors", "defaults", "pipelines"}
    assert raw["pipelines"][0]["config"]["client"]["base_url"] == "https://api.weather.example/"
