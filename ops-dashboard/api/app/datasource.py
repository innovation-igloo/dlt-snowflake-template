"""The seam between routes and data.

OPS_DASHBOARD_DATA selects the implementation: "live" (default) queries Snowflake,
"fixtures" serves recorded JSON from app/fixtures/ and never imports the connector.
Routes call these functions and know nothing about which is active, which is what
lets tests and offline dev run with zero network.
"""

import json
import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

_FIXTURES = Path(__file__).parent / "fixtures"


def _mode() -> str:
    return os.environ.get("OPS_DASHBOARD_DATA", "live")


def _fixture(name: str) -> Any:
    return json.loads((_FIXTURES / f"{name}.json").read_text())


def _iso_utc(value: Any) -> Any:
    """datetime -> ISO-8601 with a trailing Z.

    TIMESTAMP_LTZ arrives in the session zone, which db.py pins to UTC, so the
    conversion is a no-op there. TIMESTAMP_TZ does not: it keeps whatever offset
    the writer had, so formatting without converting first would stamp a Z on
    local wall time. Naive values (TIMESTAMP_NTZ) are left alone; the writers
    store UTC in them.
    """
    if isinstance(value, datetime):
        if value.tzinfo is not None:
            value = value.astimezone(UTC)
        return value.strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
    return value


def list_targets() -> list[str]:
    if _mode() == "fixtures":
        rows = _fixture("registry")
        return sorted({r["target_database"] for r in rows if r.get("schedule") is not None})
    from app import registry

    return registry.targets()


def recent_runs(target: str | None, limit: int) -> list[dict[str, Any]]:
    """Recent runs newest first, each row tagged with its target database."""
    if _mode() == "fixtures":
        runs = _fixture("runs")["runs"]
        if target:
            runs = [r for r in runs if r["target"] == target]
        return runs[:limit]

    from app import db

    # One table for every target database (DLT_DB.OPS.PIPELINE_RUNS,
    # TARGET_DATABASE column holds the uppercase registry stem), so scoping to
    # one target is a bind, not a UNION of per-target views.
    sql = "SELECT * FROM DLT_DB.OPS.PIPELINE_RUNS "
    params: dict[str, Any] = {"limit": limit}
    if target:
        sql += "WHERE TARGET_DATABASE = %(target)s "
        params["target"] = target
    sql += "ORDER BY RUN_STARTED_AT DESC LIMIT %(limit)s"
    rows = db.query(sql, params)
    return [_normalize(row) for row in rows]


def _normalize(row: dict[str, Any]) -> dict[str, Any]:
    from app import db

    # TARGET_DATABASE is the column name; `target` is the name the API and the front end
    # use. db.query lowercases keys but does not rename them, so without this the two data
    # modes disagree in a way no fixture test can catch: fixture rows already carry
    # `target`, live rows would carry `target_database`, and every consumer that does
    # row["target"] raises KeyError against a real account only.
    if "target_database" in row:
        row["target"] = row.pop("target_database")
    row["row_counts"] = db.parse_variant(row.get("row_counts"))
    row["resources"] = db.parse_variant(row.get("resources"))
    for key in ("run_started_at", "run_ended_at"):
        row[key] = _iso_utc(row.get(key))
    return row


def pipelines() -> list[dict[str, Any]]:
    """Registry pipelines as dicts: name, target, schedule, enabled."""
    if _mode() == "fixtures":
        return [
            {
                "name": r["name"],
                "target": r["target_database"],
                "schedule": r["schedule"],
                "enabled": r["enabled"],
            }
            for r in _fixture("registry")
            if r.get("schedule") is not None
        ]
    from app import registry

    return [
        {"name": p.name, "target": p.target, "schedule": p.schedule, "enabled": p.enabled}
        for p in registry.load_registry()
    ]


def runs_window(days: int, target: str | None = None) -> list[dict[str, Any]]:
    """All runs in the last `days` days, every column, tagged with target."""
    if _mode() == "fixtures":
        runs = _fixture("runs")["runs"]
        return [r for r in runs if target is None or r["target"] == target]

    from app import db

    sql = (
        "SELECT * FROM DLT_DB.OPS.PIPELINE_RUNS "
        "WHERE RUN_STARTED_AT >= DATEADD('day', -%(days)s, CURRENT_TIMESTAMP()) "
    )
    params: dict[str, Any] = {"days": days}
    if target:
        sql += "AND TARGET_DATABASE = %(target)s "
        params["target"] = target
    sql += "ORDER BY RUN_STARTED_AT DESC"
    return [_normalize(r) for r in db.query(sql, params)]


def run_by_query_id(query_id: str) -> dict[str, Any] | None:
    if _mode() == "fixtures":
        runs = _fixture("runs")["runs"]
        return next((r for r in runs if r["query_id"] == query_id), None)

    from app import db

    rows = db.query(
        "SELECT * FROM DLT_DB.OPS.PIPELINE_RUNS WHERE QUERY_ID = %(qid)s",
        {"qid": query_id},
    )
    return _normalize(rows[0]) if rows else None


def pipeline_history(target: str, name: str, days: int) -> list[dict[str, Any]]:
    if _mode() == "fixtures":
        runs = _fixture("runs")["runs"]
        return [r for r in runs if r["target"] == target and r["pipeline"] == name]

    from app import db

    sql = (
        "SELECT * FROM DLT_DB.OPS.PIPELINE_RUNS "
        "WHERE TARGET_DATABASE = %(target)s AND PIPELINE = %(name)s "
        "AND RUN_STARTED_AT >= DATEADD('day', -%(days)s, CURRENT_TIMESTAMP()) "
        "ORDER BY RUN_STARTED_AT DESC"
    )
    return [_normalize(r) for r in db.query(sql, {"target": target, "name": name, "days": days})]


def runs_before(target: str, name: str, before_iso: str, limit: int) -> list[dict[str, Any]]:
    """Prior runs of one pipeline, for the run-detail context strip."""
    if _mode() == "fixtures":
        runs = [
            r
            for r in _fixture("runs")["runs"]
            if r["target"] == target
            and r["pipeline"] == name
            and r["run_started_at"] <= before_iso
        ]
        return runs[: limit + 1]

    from app import db

    sql = (
        "SELECT * FROM DLT_DB.OPS.PIPELINE_RUNS "
        "WHERE TARGET_DATABASE = %(target)s AND PIPELINE = %(name)s "
        "AND RUN_STARTED_AT <= %(before)s "
        "ORDER BY RUN_STARTED_AT DESC LIMIT %(limit)s"
    )
    rows = db.query(
        sql,
        {"target": target, "name": name, "before": before_iso.replace("Z", ""), "limit": limit + 1},
    )
    return [_normalize(r) for r in rows]


def logs(query_id: str, severity: str | None, limit: int) -> list[dict[str, Any]]:
    if _mode() == "fixtures":
        rows = _fixture(f"logs_{query_id}") if (_FIXTURES / f"logs_{query_id}.json").exists() else []
        if severity:
            rows = [r for r in rows if r.get("severity") == severity]
        return rows[:limit]

    from app import db

    sql = (
        "SELECT EVENT_TS, SEVERITY, LOGGER_NAME, CONTAINER_NAME, LOG_FORMAT, MESSAGE "
        "FROM DLT_DB.OPS.V_LOG_LINES WHERE QUERY_ID = %(qid)s "
    )
    params: dict[str, Any] = {"qid": query_id, "limit": limit}
    if severity:
        sql += "AND SEVERITY = %(sev)s "
        params["sev"] = severity
    sql += "ORDER BY EVENT_TS LIMIT %(limit)s"
    rows = db.query(sql, params)
    for row in rows:
        row["event_ts"] = _iso_utc(row.get("event_ts"))
    return rows


def metrics(query_id: str) -> list[dict[str, Any]]:
    if _mode() == "fixtures":
        f = _FIXTURES / f"metrics_{query_id}.json"
        return _fixture(f"metrics_{query_id}") if f.exists() else []

    from app import db

    rows = db.query(
        "SELECT EVENT_TS, METRIC_NAME, METRIC_VALUE, METRIC_UNIT, METRIC_GROUP, "
        "NODE_INSTANCE_FAMILY FROM DLT_DB.OPS.V_METRICS "
        "WHERE QUERY_ID = %(qid)s ORDER BY EVENT_TS",
        {"qid": query_id},
    )
    for row in rows:
        row["event_ts"] = _iso_utc(row.get("event_ts"))
    return rows
