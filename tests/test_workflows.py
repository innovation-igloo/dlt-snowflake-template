"""Guards on the GitHub Actions workflows.

These assert two things that a reasonable person would otherwise "simplify" back into
bugs, because in both cases the wrong version looks tidier and still shows a green run.
"""

from __future__ import annotations

from pathlib import Path

import pytest

yaml = pytest.importorskip("yaml")

WORKFLOWS = Path(__file__).parent.parent / ".github" / "workflows"


def _load(name: str) -> dict:
    data = yaml.safe_load((WORKFLOWS / name).read_text())
    # YAML 1.1 parses a bare `on:` key as the boolean True.
    if True in data:
        data["on"] = data.pop(True)
    return data


@pytest.fixture(scope="module")
def deploy() -> dict:
    return _load("deploy.yml")


def test_sql_ddl_is_in_no_path_filter(deploy: dict) -> None:
    """CI must never be wired to apply sql/**.

    Those files create databases, roles and grants as SYSADMIN, USERADMIN and
    ACCOUNTADMIN. Adding them to a filter would either fail on privileges or pressure
    somebody into granting the deploy user far more than it needs. They stay a human
    `make setup-base` / `setup-prod` / `setup-source`.
    """
    # Found by `uses:` rather than by index, so adding a step above it cannot quietly
    # turn this assertion into a no-op against the wrong step.
    steps = deploy["jobs"]["changes"]["steps"]
    filter_steps = [s for s in steps if "paths-filter" in str(s.get("uses", ""))]
    assert len(filter_steps) == 1, "expected exactly one paths-filter step"
    filters = yaml.safe_load(filter_steps[0]["with"]["filters"])
    assert filters, "paths-filter declared no filters"
    for name, patterns in filters.items():
        for pattern in patterns:
            assert not pattern.startswith("sql/"), (
                f"filter {name!r} matches {pattern!r}. Account-level DDL must not be "
                "applied by CI -- see the comment on the `changes` job."
            )


def test_deploy_does_not_inherit_a_skip(deploy: dict) -> None:
    """The registry/Tasks job must not be skipped just because the image build was.

    `needs:` PROPAGATES A SKIP. Once build-image is path-filtered, a registry-only
    change skips it, and a bare `needs:` would skip the deploy job too -- so Tasks
    silently stop being reapplied while the run still reports success. `always()`
    decouples the two; the explicit result checks put back the real stop conditions.
    """
    job = deploy["jobs"]["deploy"]
    assert "build-image" in job["needs"]
    condition = " ".join(str(job["if"]).split())

    assert "always()" in condition, (
        "deploy must run even when build-image is skipped; a bare `needs:` "
        "propagates the skip and Tasks stop being reapplied"
    )
    for outcome in ("failure", "cancelled"):
        assert f"needs.build-image.result != '{outcome}'" in condition, (
            f"always() must still be gated on build-image not being {outcome}, "
            "or a broken image would deploy anyway"
        )


def test_deploy_is_manual_only_by_default(deploy: dict) -> None:
    """A cloned template must not deploy to somebody's account on push."""
    triggers = deploy["on"]
    assert "workflow_dispatch" in triggers
    assert "push" not in triggers, (
        "the push trigger ships commented out on purpose; enabling it requires the "
        "OIDC service user and repo secrets to exist first"
    )


def test_task_resume_parity_is_asserted_in_ci() -> None:
    """CI must compare tasks.sql against resume.sql.

    CREATE OR ALTER TASK resets a Task to SUSPENDED, so the deploy applies resume.sql
    straight after. If the two ever disagree about which pipelines are Tasks, some
    schedule stops on the next deploy with nothing in the log.
    """
    ci = (WORKFLOWS / "ci.yml").read_text()
    assert "CREATE OR ALTER TASK" in ci and "^ALTER TASK" in ci
    assert 'test "$tasks" = "$resumes"' in ci
