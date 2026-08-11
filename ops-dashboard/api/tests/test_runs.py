"""Fixture-mode tests for /api/runs. No network, no connector import."""

import pytest
from fastapi.testclient import TestClient

from app.main import create_app


@pytest.fixture()
def client(monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setenv("OPS_DASHBOARD_DATA", "fixtures")
    return TestClient(create_app())


def test_runs_shape(client: TestClient) -> None:
    body = client.get("/api/runs?limit=10").json()
    assert body["targets"] == ["DLT"]
    assert len(body["runs"]) == 10
    first = body["runs"][0]
    for key in ("target", "pipeline", "query_id", "task_state", "run_started_at"):
        assert key in first


def test_runs_newest_first_utc(client: TestClient) -> None:
    runs = client.get("/api/runs?limit=50").json()["runs"]
    stamps = [r["run_started_at"] for r in runs]
    assert stamps == sorted(stamps, reverse=True)
    assert all(s.endswith("Z") for s in stamps)


def test_runs_all_rows_carry_the_registered_target(client: TestClient) -> None:
    runs = client.get("/api/runs?limit=100").json()["runs"]
    assert {r["target"] for r in runs} == {"DLT"}
    assert {r["pipeline"] for r in runs} == {"sample"}


def test_row_counts_parsed(client: TestClient) -> None:
    runs = client.get("/api/runs?limit=100").json()["runs"]
    counted = [r for r in runs if r["row_counts"] is not None]
    assert counted, "fixture should contain at least one run with row counts"
    assert all(isinstance(r["row_counts"], dict) for r in counted)


def test_target_filter_and_unknown_target(client: TestClient) -> None:
    scoped = client.get("/api/runs?target=DLT").json()["runs"]
    assert scoped and all(r["target"] == "DLT" for r in scoped)
    assert client.get("/api/runs?target=NOPE").status_code == 404
