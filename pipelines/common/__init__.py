"""Shared code used by every runner package and by the CDC subsystem.

Holds the registry model, the execution machinery, structured logging and the
Snowflake connection, so no runner package ever has to import from a sibling. That rule
is what keeps `api_batch`, `db_batch` and `cdc` independent of each other.

    models.py            registry shape, validation, YAML + table loading. Import-free:
                         no dlt, no Snowflake connector, ever (CI asserts this).
    runner.py            secrets, execution, run recording, selection, the CLI.
    registry_store.py    reads the shared DLT_DB.OPS.PIPELINE_REGISTRY control table.
    observability.py     structured logging + the OPS._DLT_RUNS record.
    snowflake_session.py connect() and SPCS detection.
"""
