"""Target database derivation rules against the recorded registry fixture."""

import json
from pathlib import Path

FIXTURE = Path(__file__).parents[1] / "app" / "fixtures" / "registry.json"


def test_target_derivation() -> None:
    rows = json.loads(FIXTURE.read_text())
    targets = sorted({r["target_database"] for r in rows if r["schedule"] is not None})
    assert targets == ["DLT"]


def test_unscheduled_pipeline_excluded_by_schedule() -> None:
    rows = json.loads(FIXTURE.read_text())
    by_name = {r["name"]: r for r in rows}
    # pg_public is a shape example: no schedule, so it never becomes a Task and
    # is excluded from every derived list.
    assert by_name["pg_public"]["schedule"] is None
    assert by_name["pg_public"]["target_database"] == "DLT"
    # The derivation above is only meaningful because a scheduled row exists.
    assert by_name["sample"]["schedule"] == "0 3 * * *"
    assert by_name["sample"]["target_database"] == "DLT"
