"""Snowflake connection + SPCS detection, shared by batch and CDC.

Extracted from the batch registry_store so both the batch control-plane reads
(registry_store / registry_sync) and the CDC durable checkpoint store use one
connection strategy:

  * In-SPCS  -> an OAuth session token is mounted at /snowflake/session/token.
    Connect with authenticator="oauth" + that token, using the SNOWFLAKE_*
    env vars the SPCS runtime injects (HOST/ACCOUNT) plus DATABASE/WAREHOUSE.

  * External -> standard SNOWFLAKE_* env vars (SNOWFLAKE_USER plus either
    SNOWFLAKE_PASSWORD or SNOWFLAKE_PRIVATE_KEY_PATH / _AUTHENTICATOR). Used
    from a laptop or CI.

The connector is imported lazily so importing this module never hard-requires
snowflake-connector-python (the YAML / local paths must work without it).
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

# Snowflake mounts the OAuth session token here for any container running in SPCS.
_SPCS_TOKEN_PATH = "/snowflake/session/token"


class SnowflakeSessionError(RuntimeError):
    """Raised when a Snowflake connection cannot be established from the environment."""


def in_spcs() -> bool:
    """True when running inside an SPCS container (OAuth token file present)."""
    return Path(_SPCS_TOKEN_PATH).exists()


def connect():  # noqa: ANN201 — returns a snowflake.connector connection
    """Open a snowflake-connector-python connection for the current environment."""
    import snowflake.connector  # noqa: PLC0415

    database = os.environ.get("SNOWFLAKE_DATABASE", "DLT_DB")
    warehouse = os.environ.get("SNOWFLAKE_WAREHOUSE", "DLT_WH")

    if in_spcs():
        token = Path(_SPCS_TOKEN_PATH).read_text()
        return snowflake.connector.connect(
            host=os.environ["SNOWFLAKE_HOST"],
            account=os.environ["SNOWFLAKE_ACCOUNT"],
            token=token,
            authenticator="oauth",
            database=database,
            warehouse=warehouse,
        )

    # External (local / CI). Password or key-pair via standard env vars.
    account = os.environ.get("SNOWFLAKE_ACCOUNT")
    user = os.environ.get("SNOWFLAKE_USER")
    if not account or not user:
        raise SnowflakeSessionError(
            "cannot connect to Snowflake: set SNOWFLAKE_ACCOUNT and SNOWFLAKE_USER "
            "(plus SNOWFLAKE_PASSWORD or a key-pair) for external access, or run "
            "where /snowflake/session/token is mounted."
        )

    kwargs: dict[str, Any] = {
        "account": account,
        "user": user,
        "database": database,
        "warehouse": warehouse,
    }
    if os.environ.get("SNOWFLAKE_PASSWORD"):
        kwargs["password"] = os.environ["SNOWFLAKE_PASSWORD"]
    if os.environ.get("SNOWFLAKE_AUTHENTICATOR"):
        kwargs["authenticator"] = os.environ["SNOWFLAKE_AUTHENTICATOR"]
    if os.environ.get("SNOWFLAKE_ROLE"):
        kwargs["role"] = os.environ["SNOWFLAKE_ROLE"]
    if os.environ.get("SNOWFLAKE_PRIVATE_KEY_PATH"):
        kwargs["private_key_file"] = os.environ["SNOWFLAKE_PRIVATE_KEY_PATH"]

    return snowflake.connector.connect(**kwargs)
