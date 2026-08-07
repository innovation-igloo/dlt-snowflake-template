"""Tests for the control-plane connection. No Snowflake, no network.

The connector is never actually called: these assert the kwargs `connect()` would pass, by
substituting a fake connector. That is the part that goes wrong, and it goes wrong in a way
that blames the credential rather than the code.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import pytest

_ROOT = Path(__file__).parent.parent.resolve()

from pipelines.common import snowflake_session  # noqa: E402
from pipelines.common.snowflake_session import SnowflakeSessionError, connect, in_spcs  # noqa: E402

_ENV_VARS = (
    "SNOWFLAKE_ACCOUNT",
    "SNOWFLAKE_USER",
    "SNOWFLAKE_PASSWORD",
    "SNOWFLAKE_TOKEN",
    "SNOWFLAKE_AUTHENTICATOR",
    "SNOWFLAKE_ROLE",
    "SNOWFLAKE_PRIVATE_KEY_PATH",
    "SNOWFLAKE_DATABASE",
    "SNOWFLAKE_WAREHOUSE",
)


@pytest.fixture
def captured(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """Clear every credential var and capture the kwargs connect() would use."""
    for var in _ENV_VARS:
        monkeypatch.delenv(var, raising=False)
    # Never in SPCS for these tests, whatever the machine looks like.
    monkeypatch.setattr(snowflake_session, "in_spcs", lambda: False)

    seen: dict[str, Any] = {}

    class FakeConnector:
        @staticmethod
        def connect(**kwargs: Any) -> str:
            seen.update(kwargs)
            return "connection"

    class FakeModule:
        connector = FakeConnector

    monkeypatch.setitem(sys.modules, "snowflake", FakeModule)
    monkeypatch.setitem(sys.modules, "snowflake.connector", FakeConnector)
    return seen


def test_spcs_detection_uses_a_file_not_an_env_var(monkeypatch: pytest.MonkeyPatch) -> None:
    """Nothing on a laptop can fake being in SPCS by exporting a variable."""
    monkeypatch.setenv("SNOWFLAKE_HOST", "anything")
    monkeypatch.setenv("IN_SPCS", "true")
    assert in_spcs() is Path("/snowflake/session/token").exists()


def test_missing_account_or_user_raises_with_a_usable_message(
    captured: dict[str, Any],
) -> None:
    with pytest.raises(SnowflakeSessionError) as exc:
        connect()
    message = str(exc.value)
    assert "SNOWFLAKE_ACCOUNT" in message
    assert "SNOWFLAKE_USER" in message
    # Names the command that produces them, rather than leaving the reader to guess.
    assert "make snow-env" in message


def test_a_pat_is_passed_as_token_never_as_password(
    captured: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """THE BUG THIS FIXES, which was live in this template before Group E.

    deploy/snow_env.py has always emitted SNOWFLAKE_TOKEN for a PAT connection, but
    connect() only read PASSWORD / AUTHENTICATOR / ROLE / PRIVATE_KEY_PATH. So a PAT
    connection sent the authenticator with NO credential, and the connector answered
    "Programmatic access token is invalid" -- blaming a perfectly good token.

    For the Python connector the PROGRAMMATIC_ACCESS_TOKEN branch builds
    AuthByPAT(self._token), so it reads `token` and nothing else.
    """
    monkeypatch.setenv("SNOWFLAKE_ACCOUNT", "acct")
    monkeypatch.setenv("SNOWFLAKE_USER", "usr")
    monkeypatch.setenv("SNOWFLAKE_TOKEN", "pat-value")
    monkeypatch.setenv("SNOWFLAKE_AUTHENTICATOR", "PROGRAMMATIC_ACCESS_TOKEN")

    connect()

    assert captured["token"] == "pat-value"
    assert captured["authenticator"] == "PROGRAMMATIC_ACCESS_TOKEN"
    assert "password" not in captured, "a PAT must never be sent as a password"


def test_password_auth_sends_password_and_no_token(
    captured: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SNOWFLAKE_ACCOUNT", "acct")
    monkeypatch.setenv("SNOWFLAKE_USER", "usr")
    monkeypatch.setenv("SNOWFLAKE_PASSWORD", "pw")

    connect()

    assert captured["password"] == "pw"
    assert "token" not in captured
    assert "authenticator" not in captured


def test_key_pair_auth_sends_a_file_path(
    captured: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SNOWFLAKE_ACCOUNT", "acct")
    monkeypatch.setenv("SNOWFLAKE_USER", "usr")
    monkeypatch.setenv("SNOWFLAKE_PRIVATE_KEY_PATH", "/tmp/key.p8")

    connect()

    assert captured["private_key_file"] == "/tmp/key.p8"
    assert "password" not in captured
    assert "token" not in captured


def test_control_plane_defaults_target_dlt_db(
    captured: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The registry lives in DLT_DB regardless of which data database a load targets."""
    monkeypatch.setenv("SNOWFLAKE_ACCOUNT", "acct")
    monkeypatch.setenv("SNOWFLAKE_USER", "usr")
    monkeypatch.setenv("SNOWFLAKE_PASSWORD", "pw")

    connect()

    assert captured["database"] == "DLT_DB"
    assert captured["warehouse"] == "DLT_WH"
