"""Tests for the Task generator. No Snowflake, no network, no dlt.

Every assertion here corresponds to a production failure that a code review would not
catch, because the SQL is valid either way:

    D2  a fixed job-service NAME works exactly once, then collides for 30 days
    D3  EXTERNAL_ACCESS_INTEGRATIONS after the specification is a compile error
    D4  CREATE OR ALTER TASK silently resets a running Task to suspended
    D5  a scheduled job with no secret binding raises KeyError at 09:00 UTC

The clause-order and NAME behaviours were verified against Snowflake by compiling both
forms; see the comments in deploy/tasks/generate_tasks.py.
"""

from __future__ import annotations

from pathlib import Path

import pytest

_ROOT = Path(__file__).parent.parent.resolve()

pytest.importorskip("yaml")

from deploy.tasks.generate_tasks import (  # noqa: E402
    render_spec,
    resume_sql,
    task_sql,
)
from pipelines.common.models import (  # noqa: E402
    PipelineSpec,
    RegistryError,
    load_all_registries,
)


def _scheduled(**overrides) -> PipelineSpec:
    fields = {
        "name": "orders",
        "source": "rest_api",
        "config": {"client": {"base_url": "https://api.example.com/"}},
        "schedule": "0 9 * * *",
        "database": "SALES",
        "secret": "DLT_DB.OPS.SALES_API_KEY",
        "env_var": "SOURCES__SALES__API_KEY",
        "external_access": "SALES_API_EAI",
    }
    fields.update(overrides)
    return PipelineSpec(**fields)


# ---------------------------------------------------------------------------
# D1 the spec is rendered here and inlined
# ---------------------------------------------------------------------------


def test_spec_is_inlined_not_referenced_from_a_stage() -> None:
    """Server-side rendering fails with 'pypi_shared_repository does not exist'."""
    sql = task_sql(_scheduled())
    assert "FROM SPECIFICATION $$" in sql
    # The abandoned design, which must not come back.
    assert "SPECIFICATION_TEMPLATE_FILE" not in sql
    assert "@DLT_DB.DEPLOY.SPECS" not in sql
    assert "USING (" not in sql


def test_rendered_spec_carries_the_pipeline_and_resolved_database() -> None:
    sql = task_sql(_scheduled())
    assert "- orders" in sql
    # The stem SALES resolves to the PROD database: a Task IS the production schedule.
    assert "DESTINATION__SNOWFLAKE__CREDENTIALS__DATABASE: SALES_PROD_DB" in sql
    assert "SALES_DEV_DB" not in sql


def test_comments_are_stripped_from_the_inlined_spec() -> None:
    """The point of inlining is that you can read what will run."""
    rendered = render_spec(_scheduled(), "SALES_PROD_DB")
    assert "#" not in rendered
    assert rendered.startswith("spec:")


def test_an_inline_trailing_comment_would_keep_its_value() -> None:
    """Only lines that are ENTIRELY a comment are dropped.

    Documents the limitation rather than the behaviour: an inline `key: value  # note`
    survives with its comment attached, which is harmless in YAML but worth knowing
    before someone adds one and expects it to vanish.
    """
    template = "spec:\n  a: 1  # trailing\n  # whole line\n  b: {{ pipeline }}\n"
    rendered = render_spec(_scheduled(), "SALES_PROD_DB", template=template)
    assert "a: 1  # trailing" in rendered
    assert "whole line" not in rendered


def test_comments_are_stripped_before_substitution() -> None:
    """A comment must not be able to declare a required variable.

    The template's own header documents the placeholder syntax by writing a placeholder.
    Substituting first made that prose a variable the registry could never fill, and the
    generator refused to emit anything at all.
    """
    template = "# see {{ nonexistent }} for details\nspec:\n  a: {{ pipeline }}\n"
    rendered = render_spec(_scheduled(), "SALES_PROD_DB", template=template)
    assert rendered.strip() == "spec:\n  a: orders"


def test_unfillable_placeholder_raises_rather_than_rendering_literally() -> None:
    """`{{ secret }}` left in the YAML is valid YAML, and fails much later."""
    template = "spec:\n  s: {{ secret }}\n"
    with pytest.raises(RegistryError, match="job spec needs secret"):
        render_spec(_scheduled(secret=None), "SALES_PROD_DB", template=template)


# ---------------------------------------------------------------------------
# D2 no NAME on EXECUTE JOB SERVICE
# ---------------------------------------------------------------------------


def test_no_job_service_name_is_emitted() -> None:
    """A completed job service is retained 30 days, so a fixed name works exactly once.

    The second fire of a daily Task fails with "Object ... already exists", which looks
    healthy on the first morning and broken every morning after. There is no OR REPLACE.
    """
    sql = task_sql(_scheduled())
    assert "NAME =" not in sql
    assert "dlt_job_" not in sql


def test_comment_carries_the_pipeline_name_instead() -> None:
    """Omitting NAME means Snowflake generates JOB_<uuid>; COMMENT keeps it findable.

    Via: SHOW SERVICES IN SCHEMA DLT_DB.DEPLOY;  -- the `comment` column
    """
    assert "COMMENT = 'orders'" in task_sql(_scheduled())


# ---------------------------------------------------------------------------
# D3 clause order
# ---------------------------------------------------------------------------


def test_external_access_precedes_the_specification() -> None:
    """Verified against Snowflake: after FROM SPECIFICATION it is a syntax error.

        syntax error line 14 at position 4 unexpected 'EXTERNAL_ACCESS_INTEGRATIONS'.
    """
    sql = task_sql(_scheduled())
    eai_at = sql.index("EXTERNAL_ACCESS_INTEGRATIONS")
    spec_at = sql.index("FROM SPECIFICATION")
    assert eai_at < spec_at, "EAI must precede FROM or the Task will not compile"


def test_clause_order_is_pool_then_comment_then_eai_then_from() -> None:
    sql = task_sql(_scheduled())
    order = [
        sql.index("IN COMPUTE POOL"),
        sql.index("COMMENT ="),
        sql.index("EXTERNAL_ACCESS_INTEGRATIONS"),
        sql.index("FROM SPECIFICATION"),
    ]
    assert order == sorted(order)


def test_no_eai_clause_when_the_pipeline_declares_none() -> None:
    """A pipeline needing no egress must not emit an empty clause."""
    sql = task_sql(_scheduled(external_access=None, schedule="0 9 * * *", secret="s", env_var="e"))
    assert "EXTERNAL_ACCESS_INTEGRATIONS" not in sql


# ---------------------------------------------------------------------------
# D4 resume is a separate output
# ---------------------------------------------------------------------------


def test_resume_sql_is_emitted_separately() -> None:
    """CREATE OR ALTER TASK resets a Task to SUSPENDED, silently.

    Applying tasks.sql over a running schedule stops it: the DDL succeeds, nothing errors,
    and the next cron fire never happens.
    """
    assert resume_sql(_scheduled()) == "ALTER TASK DLT_DB.OPS.dlt_task_orders RESUME;\n"


def test_task_sql_leaves_resume_commented_out() -> None:
    """Interactively, generating a schedule and starting one are different decisions."""
    sql = task_sql(_scheduled())
    assert "-- ALTER TASK DLT_DB.OPS.dlt_task_orders RESUME;" in sql
    # Not an active statement.
    assert "\nALTER TASK" not in sql


def test_the_two_outputs_agree_on_which_pipelines_are_tasks() -> None:
    """Same spec.schedule test in both, so the counts cannot drift.

    CI asserts this on the emitted files; this asserts it on the functions.
    """
    registry = load_all_registries()
    tasks = [s for s in registry.pipelines if "CREATE OR ALTER TASK" in task_sql(s)]
    resumes = [s for s in registry.pipelines if resume_sql(s).startswith("ALTER TASK")]
    assert [s.name for s in tasks] == [s.name for s in resumes]


# ---------------------------------------------------------------------------
# D5 the secret binding
# ---------------------------------------------------------------------------


def test_secret_binding_is_rendered_into_the_spec() -> None:
    sql = task_sql(_scheduled())
    assert "snowflakeSecret: DLT_DB.OPS.SALES_API_KEY" in sql
    assert "envVarName: SOURCES__SALES__API_KEY" in sql
    assert "secretKeyRef: secret_string" in sql


def test_a_schedule_without_bindings_is_rejected_at_validation() -> None:
    """Before the generator ever runs. A Task passes no arguments."""
    with pytest.raises(RegistryError, match="has a schedule but does not declare"):
        PipelineSpec(
            name="x",
            source="rest_api",
            config={"client": {}},
            schedule="0 9 * * *",
        ).validate()


def test_validation_names_every_missing_binding() -> None:
    with pytest.raises(RegistryError) as exc:
        PipelineSpec(
            name="x", source="rest_api", config={"client": {}}, schedule="0 9 * * *"
        ).validate()
    for field in ("secret", "env_var", "external_access"):
        assert field in str(exc.value)


def test_unscheduled_pipelines_need_no_bindings() -> None:
    """`sample` is the case: manual-only, no secret, no egress."""
    PipelineSpec(name="sample", source="sample", config={"n_customers": 1}).validate()


# ---------------------------------------------------------------------------
# Skipping
# ---------------------------------------------------------------------------


def test_unscheduled_pipeline_is_skipped_with_a_comment_not_an_error() -> None:
    """"Not scheduled" is expressed by omission, which is how `sample` stays manual."""
    spec = PipelineSpec(name="sample", source="sample", config={"n_customers": 1})
    assert task_sql(spec) == "-- skipped 'sample': no schedule in registry\n"
    assert resume_sql(spec) == "-- skipped 'sample': no schedule in registry\n"


def test_task_name_is_schema_qualified() -> None:
    """The grant is CREATE TASK ON SCHEMA DLT_DB.OPS, and CI sets no current schema."""
    assert "CREATE OR ALTER TASK DLT_DB.OPS.dlt_task_orders" in task_sql(_scheduled())


def test_unnamed_job_service_schema_has_a_create_service_grant() -> None:
    """The Task's own schema must be grantable to create services in.

    These two facts are coupled and live in different files, so it is easy to change one
    and not the other:

      * task_sql() emits no `NAME =`, because a completed job service lingers 30 days
        with no OR REPLACE, so a fixed name works exactly once.
      * An UNNAMED job service is therefore created in the schema of the submitting
        Task, not in DEPLOY.

    If sql/base/02_control_plane.sql only grants CREATE SERVICE on DEPLOY, every
    scheduled Task fails on first fire with "Insufficient privileges to operate on
    schema 'OPS'" -- a message that points at the Task, not at the missing grant.

    Deliberately driven by a synthetic spec rather than the registry, and never
    skipped. The template ships with nothing scheduled, so a registry-driven version
    of this test is silent in exactly the state the template is distributed in, and
    would first run on a user's machine after they add a schedule, which is too late
    to learn the grant is missing. Real scheduled entries are checked too when they
    exist, so a registry that moves the Task somewhere unexpected is still caught.
    """
    from pipelines.common.models import load_all_registries  # noqa: PLC0415 — keeps this module importable with no runtime deps

    specs = [_scheduled(), *(s for s in load_all_registries().pipelines if s.schedule)]

    ddl = "\n".join(task_sql(s) for s in specs)
    assert "NAME =" not in ddl, "an unnamed job service is what makes this test necessary"

    # "CREATE OR ALTER TASK DLT_DB.OPS.dlt_task_x" -> DLT_DB.OPS
    schemas = {
        ".".join(line.split()[4].split(".")[:2])
        for line in ddl.splitlines()
        if line.startswith("CREATE OR ALTER TASK")
    }
    assert schemas, "no Task DDL found"

    # Comments are stripped before the search. A raw substring check is satisfied by a
    # grant that has been commented out, which is exactly how someone disables one while
    # debugging, so without this the test passes while the deployed account lacks the
    # privilege. Verified: commenting the line out used to keep this test green.
    control_plane = "\n".join(
        line.split("--")[0]
        for line in (
            Path(__file__).parent.parent / "sql" / "base" / "02_control_plane.sql"
        ).read_text().upper().splitlines()
    )

    for schema in schemas:
        assert f"GRANT CREATE SERVICE ON SCHEMA {schema.upper()}" in control_plane, (
            f"Tasks are created in {schema}, and they submit UNNAMED job services, so "
            f"that schema needs GRANT CREATE SERVICE. Add it to "
            f"sql/base/02_control_plane.sql or the first scheduled run fails."
        )
