"""Tests for the SPCS spec templates. No Snowflake, no network.

WHY THIS EXISTS
    generate_tasks.py substitutes placeholders with a REGEX rather than Jinja, so that it
    runs in CI with pyyaml alone (no dlt, no Snowflake connector). A regex is equivalent to
    Jinja only for a template containing nothing but simple `{{ name }}` placeholders.

    These tests are what make that trade safe. They parse each template with the REAL
    Jinja engine and assert the required-variable set EXACTLY, so a loop, a conditional or
    a filter cannot be added without failing here first. jinja2 is a dev-only dependency
    existing solely for this, and it is the only way to catch a bad placeholder without
    spending a container run.
"""

from __future__ import annotations

from pathlib import Path

import pytest

_ROOT = Path(__file__).parent.parent.resolve()

jinja2 = pytest.importorskip("jinja2")
yaml = pytest.importorskip("yaml")

from jinja2 import Environment, meta  # noqa: E402

SPCS = _ROOT / "deploy" / "spcs"

# The variable set each template is allowed to require. Exact, not a subset: an extra
# placeholder means generate_tasks.py or the Makefile has to supply something new, and
# leaving one unfilled renders as literal `{{ name }}` inside YAML Snowflake accepts.
EXPECTED: dict[str, set[str]] = {
    "dlt_job.tmpl.yaml": {"pipeline", "database", "secret", "env_var"},
    "dlt_dev_job.tmpl.yaml": {"pipeline", "dataset", "secret", "env_var"},
    "dlt_dev_job_nosecret.tmpl.yaml": {"pipeline", "dataset"},
    "cdc_service.tmpl.yaml": {"pipeline", "key_secret", "src_secret"},
}


def _templates() -> list[str]:
    return sorted(p.name for p in SPCS.glob("*.tmpl.yaml"))


def _strip_comments(source: str) -> str:
    """Drop whole-comment lines, exactly as generate_tasks.render_spec does.

    Comments are documentation, not spec, so they take no part in substitution. That
    matters here for a concrete reason: the templates' headers explain the placeholder
    syntax BY WRITING PLACEHOLDERS, including prose like `{{ ... }}`. Jinja cannot parse
    that at all, and a regex would treat it as a required variable. Both engines must see
    the same comment-free text or the comparison below is meaningless.
    """
    return "\n".join(
        line for line in source.splitlines() if not line.lstrip().startswith("#")
    )


def _source(name: str) -> str:
    return _strip_comments((SPCS / name).read_text())


def test_every_template_is_covered_by_this_test() -> None:
    """A new template must be added to EXPECTED, not silently untested."""
    assert set(_templates()) == set(EXPECTED), (
        "deploy/spcs/*.tmpl.yaml and EXPECTED have drifted; add the new template here"
    )


@pytest.mark.parametrize("name", sorted(EXPECTED))
def test_template_requires_exactly_the_expected_variables(name: str) -> None:
    source = _source(name)
    found = meta.find_undeclared_variables(Environment().parse(source))
    assert found == EXPECTED[name], (
        f"{name} requires {sorted(found)}, expected {sorted(EXPECTED[name])}"
    )


@pytest.mark.parametrize("name", sorted(EXPECTED))
def test_template_uses_no_jinja_control_flow(name: str) -> None:
    """A regex cannot evaluate a loop, a conditional or a filter.

    Substitution would silently leave the construct in place, producing YAML that is
    either invalid or quietly wrong.
    """
    source = _source(name)
    for construct in ("{%", "%}", "{#"):
        assert construct not in source, f"{name} uses Jinja control flow: {construct}"
    # A filter would live inside a placeholder; `|` is legitimate elsewhere in YAML.
    inside = "".join(part.split("}}")[0] for part in source.split("{{")[1:])
    assert "|" not in inside, f"{name} uses a Jinja filter inside a placeholder"


@pytest.mark.parametrize("name", sorted(EXPECTED))
def test_template_is_valid_yaml_once_rendered(name: str) -> None:
    """A template that only parses after substitution is still a template that can break.

    Rendered with placeholder values through Jinja, the result must be loadable YAML with
    the `spec:` key Snowflake expects.
    """
    values = {var: f"VALUE_{var.upper()}" for var in EXPECTED[name]}
    rendered = Environment().from_string(_source(name)).render(**values)

    parsed = yaml.safe_load(rendered)
    assert "spec" in parsed, f"{name} renders without a top-level `spec:` key"
    assert parsed["spec"].get("containers"), f"{name} renders no containers"


def test_prod_template_binds_a_secret() -> None:
    """D5. Without this block a scheduled run raises KeyError from dlt.secrets at 09:00.

    Asserted on the rendered YAML rather than the text, so a commented-out block or one
    nested in the wrong place fails.
    """
    values = {v: f"VALUE_{v.upper()}" for v in EXPECTED["dlt_job.tmpl.yaml"]}
    container = yaml.safe_load(
        Environment().from_string(_source("dlt_job.tmpl.yaml")).render(**values)
    )["spec"]["containers"][0]

    secrets = container.get("secrets")
    assert secrets, "the prod job template declares no secrets block"
    assert secrets[0]["snowflakeSecret"] == "VALUE_SECRET"
    assert secrets[0]["envVarName"] == "VALUE_ENV_VAR"
    assert secrets[0]["secretKeyRef"] == "secret_string"


def test_prod_template_takes_its_database_from_the_registry() -> None:
    """B8. A hardcoded DLT_PROD_DB would ignore the pipeline's `database` stem."""
    body = _source("dlt_job.tmpl.yaml")
    assert "{{ database }}" in body
    assert "DLT_PROD_DB" not in body


# The three job templates. cdc_service is a long-running service, not a batch job, and
# the observability layer filters on snow.service.type = 'Job', so it is out of scope.
BATCH_TEMPLATES = (
    "dlt_job.tmpl.yaml",
    "dlt_dev_job.tmpl.yaml",
    "dlt_dev_job_nosecret.tmpl.yaml",
)

METRIC_GROUPS = {"system", "system_limits", "status", "network", "storage"}


@pytest.mark.parametrize("name", BATCH_TEMPLATES)
def test_platform_monitor_is_a_sibling_of_containers(name: str) -> None:
    """platformMonitor must sit at spec level, NOT inside a container.

    This is the failure mode worth a test of its own, because every other check passes
    when it is wrong. Nested under a container the document is still valid YAML, the
    spec still has a `containers` key, `test_template_is_valid_yaml_once_rendered`
    still passes, and Snowflake accepts the spec without complaint. The only symptom is
    that no metric ever arrives, which surfaces days later as NULL resource columns in
    the observability layer, looking like a collection bug rather than an indentation
    one.

    Asserted on the PARSED document rather than the text, so indentation is what is
    actually being tested. A text search for "platformMonitor" would pass either way.
    """
    values = {var: f"VALUE_{var.upper()}" for var in EXPECTED[name]}
    spec = yaml.safe_load(
        Environment().from_string(_source(name)).render(**values)
    )["spec"]

    assert "platformMonitor" in spec, (
        f"{name} has no spec-level platformMonitor, so this job collects no metrics. "
        "Container logs arrive without configuration; metrics do not."
    )

    for container in spec.get("containers") or []:
        assert "platformMonitor" not in container, (
            f"{name} nests platformMonitor inside container {container.get('name')!r}. "
            "It must be a sibling of `containers` at two spaces. Nested, it is valid "
            "YAML that silently collects nothing."
        )

    groups = set(spec["platformMonitor"]["metricConfig"]["groups"])
    assert groups == METRIC_GROUPS, (
        f"{name} requests {sorted(groups)}, expected {sorted(METRIC_GROUPS)}. "
        "Adding a group later means re-applying the whole fleet, so they are all on."
    )


def test_the_regex_and_jinja_agree_on_the_prod_template() -> None:
    """The actual trade being made: regex substitution must equal Jinja's result."""
    from deploy.tasks.generate_tasks import render_spec  # noqa: PLC0415

    from pipelines.common.models import PipelineSpec  # noqa: PLC0415

    spec = PipelineSpec(
        name="orders",
        source="rest_api",
        config={"client": {}},
        schedule="0 9 * * *",
        database="SALES",
        secret="DLT_DB.OPS.SALES_API_KEY",
        env_var="SOURCES__SALES__API_KEY",
        external_access="SALES_API_EAI",
    )
    by_regex = render_spec(spec, "SALES_PROD_DB")

    by_jinja = (
        Environment()
        .from_string(_source("dlt_job.tmpl.yaml"))
        .render(
            pipeline="orders",
            database="SALES_PROD_DB",
            secret="DLT_DB.OPS.SALES_API_KEY",
            env_var="SOURCES__SALES__API_KEY",
        )
        .strip()
        + "\n"
    )

    assert by_regex == by_jinja
