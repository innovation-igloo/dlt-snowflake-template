"""Target database and pipeline discovery from DLT_DB.OPS.PIPELINE_REGISTRY.

The registry is the only source that knows the target database list, the
pipeline-to-target mapping, and the cron schedules. The run table cannot serve
any of those: it only contains runs that happened. Nothing here is hardcoded to
a target, so a new target database is a registry row, not a code change.

Target identity is TARGET_DATABASE, not SOURCE: SOURCE describes the extractor
('sample', 'sql_database'). Rows with a null SCHEDULE are shape examples that
never become production Tasks, and are excluded by requiring a schedule.
DLT_DB.OPS.PIPELINE_RUNS spells TARGET_DATABASE with the same uppercase stems,
so registry values compare directly against the table with no case folding.
"""

import time
from dataclasses import dataclass

from app import db

_TTL_SECONDS = 60


@dataclass(frozen=True)
class Pipeline:
    name: str
    target: str
    schedule: str  # 5-field cron, UTC
    enabled: bool


_cache: tuple[float, list[Pipeline]] | None = None


def load_registry() -> list[Pipeline]:
    global _cache
    now = time.monotonic()
    if _cache is not None and now - _cache[0] < _TTL_SECONDS:
        return _cache[1]
    rows = db.query(
        """
        SELECT NAME, SCHEDULE, TARGET_DATABASE, ENABLED
        FROM DLT_DB.OPS.PIPELINE_REGISTRY
        WHERE SCHEDULE IS NOT NULL
        ORDER BY TARGET_DATABASE, NAME
        """
    )
    pipelines = [
        Pipeline(
            name=r["name"],
            target=r["target_database"],
            schedule=r["schedule"],
            enabled=bool(r["enabled"]),
        )
        for r in rows
    ]
    _cache = (now, pipelines)
    return pipelines


def targets() -> list[str]:
    return sorted({p.target for p in load_registry()})


def pipelines_for(target: str) -> list[Pipeline]:
    return [p for p in load_registry() if p.target == target]


def invalidate() -> None:
    global _cache
    _cache = None
