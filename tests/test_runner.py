"""Tests for the runner machinery added in Group B. No Snowflake, no network.

Each test here corresponds to a failure mode that is silent in production: a token that
resolves to the wrong window, a constant stamped from the wrong loop iteration, a backfill
that quietly narrows itself, or a merge that appends forever.
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import pytest

_ROOT = Path(__file__).parent.parent.resolve()

pytest.importorskip("dlt")

from pipelines.api_batch.config_transforms import (  # noqa: E402
    apply_constants,
    apply_params,
)
from pipelines.common.models import PipelineSpec  # noqa: E402
from pipelines.common.runner import (  # noqa: E402
    check_merge_keys,
    iter_secret_refs,
    parse_params,
    resolve_tokens,
    token_values,
)

# ---------------------------------------------------------------------------
# B2 tokens
# ---------------------------------------------------------------------------


def test_token_values_are_read_at_run_time() -> None:
    fixed = datetime(2026, 3, 5, 12, 0, tzinfo=timezone.utc)
    tokens = token_values(fixed)
    assert tokens["{today}"] == "2026-03-05"
    assert tokens["{yesterday}"] == "2026-03-04"
    assert tokens["{current_year}"] == "2026"
    assert tokens["{current_month}"] == "2026-03"


def test_yesterday_crosses_a_month_boundary() -> None:
    tokens = token_values(datetime(2026, 3, 1, tzinfo=timezone.utc))
    assert tokens["{yesterday}"] == "2026-02-28"


def test_resolve_tokens_replaces_only_exact_matches() -> None:
    """Substring substitution would rewrite unrelated strings containing braces.

    The case that matters in this repo is rest_api's own `{incremental.start_value}`
    placeholder, which must survive untouched.
    """
    tokens = token_values(datetime(2026, 3, 5, tzinfo=timezone.utc))
    config = {
        "resources": [
            {
                "endpoint": {
                    "params": {
                        "since": "{today}",
                        "cursor": "{incremental.start_value}",
                        "note": "runs {today} onwards",
                        "depth": 3,
                    }
                }
            }
        ]
    }
    params = resolve_tokens(config, tokens)["resources"][0]["endpoint"]["params"]

    assert params["since"] == "2026-03-05"
    # Not a known token: left alone for rest_api to interpret.
    assert params["cursor"] == "{incremental.start_value}"
    # Contains a token but is not equal to one: untouched.
    assert params["note"] == "runs {today} onwards"
    # Non-strings pass through.
    assert params["depth"] == 3


def test_resolve_tokens_does_not_mutate_the_input() -> None:
    config = {"a": "{today}"}
    resolve_tokens(config, token_values())
    assert config["a"] == "{today}"


# ---------------------------------------------------------------------------
# B3 constants
# ---------------------------------------------------------------------------


def test_constants_bind_per_resource_not_per_loop() -> None:
    """The bug a factory prevents: a lambda in the loop closes over the loop variable.

    With an inline lambda every resource would stamp the LAST resource's value. Nothing
    raises; the rows are simply wrong, which is why this is asserted rather than trusted.
    """
    cfg = {
        "resources": [
            {"name": "a", "constants": {"kind": "first"}},
            {"name": "b", "constants": {"kind": "second"}},
            {"name": "c", "constants": {"kind": "third"}},
        ]
    }
    apply_constants(cfg)

    stamped = [entry["processing_steps"][0]["map"]({"id": 1}) for entry in cfg["resources"]]
    assert [row["kind"] for row in stamped] == ["first", "second", "third"]


def test_constants_key_is_removed_before_dlt_sees_it() -> None:
    """dlt validates a resource against a TypedDict and rejects unknown fields."""
    cfg = {"resources": [{"name": "a", "constants": {"kind": "x"}}]}
    apply_constants(cfg)
    assert "constants" not in cfg["resources"][0]
    assert "processing_steps" in cfg["resources"][0]


def test_constants_appends_to_existing_processing_steps() -> None:
    sentinel = {"map": lambda row: row}
    cfg = {
        "resources": [
            {"name": "a", "constants": {"kind": "x"}, "processing_steps": [sentinel]}
        ]
    }
    apply_constants(cfg)
    steps = cfg["resources"][0]["processing_steps"]
    assert len(steps) == 2
    assert steps[0] is sentinel


def test_constants_absent_or_empty_is_a_no_op() -> None:
    cfg = {"resources": [{"name": "a"}, {"name": "b", "constants": {}}]}
    apply_constants(cfg)
    assert "processing_steps" not in cfg["resources"][0]
    assert "processing_steps" not in cfg["resources"][1]


# ---------------------------------------------------------------------------
# B4 params
# ---------------------------------------------------------------------------


def test_parse_params_repeated_key_accumulates() -> None:
    """`ids[]=1 ids[]=2` is ONE filter with two values.

    A plain dict would keep only the last and silently narrow the backfill.
    """
    parsed = parse_params(["ids[]=1", "ids[]=2", "state=all"])
    assert parsed[None]["ids[]"] == ["1", "2"]
    assert parsed[None]["state"] == "all"


def test_parse_params_qualified_form_targets_a_named_resource() -> None:
    parsed = parse_params(["issues:state=all", "since=2024-01-01"])
    assert parsed["issues"] == {"state": "all"}
    assert parsed[None] == {"since": "2024-01-01"}


def test_parse_params_splits_on_the_first_delimiter_only() -> None:
    # Values routinely contain '=' and ':'; only the first of each is structural.
    parsed = parse_params(["filter=a=b", "res:url=http://x/y"])
    assert parsed[None]["filter"] == "a=b"
    assert parsed["res"]["url"] == "http://x/y"


@pytest.mark.parametrize("bad", ["novalue", "=novalue", "res:=1", ":key=1"])
def test_parse_params_rejects_malformed_input(bad: str) -> None:
    with pytest.raises(ValueError):
        parse_params([bad])


def test_apply_params_deep_copies_because_yaml_anchors_share_objects() -> None:
    """Two pipelines can hold the SAME dict object through a YAML anchor.

    Mutating in place would change the other pipeline's config.
    """
    shared_endpoint = {"path": "issues", "params": {"state": "open"}}
    config = {"resources": [{"name": "issues", "endpoint": shared_endpoint}]}

    updated = apply_params(config, {"issues": {"state": "all"}})

    assert updated["resources"][0]["endpoint"]["params"]["state"] == "all"
    # The original is untouched.
    assert shared_endpoint["params"]["state"] == "open"


def test_apply_params_promotes_a_bare_endpoint_string() -> None:
    config = {"resources": [{"name": "issues", "endpoint": "issues"}]}
    updated = apply_params(config, {"issues": {"state": "all"}})
    assert updated["resources"][0]["endpoint"] == {"path": "issues", "params": {"state": "all"}}


def test_apply_params_rejects_an_unknown_resource_name() -> None:
    config = {"resources": [{"name": "issues", "endpoint": "issues"}]}
    with pytest.raises(ValueError, match="does not declare"):
        apply_params(config, {"typo": {"state": "all"}})


# ---------------------------------------------------------------------------
# B6 preflight
# ---------------------------------------------------------------------------


def test_iter_secret_refs_finds_nested_references() -> None:
    config = {
        "client": {"auth": {"token": "secret:sources.a.token"}},
        "resources": [{"name": "x", "key": "secret:sources.b.key"}, {"name": "y"}],
        "literal": "not-a-secret",
    }
    assert sorted(iter_secret_refs(config)) == ["sources.a.token", "sources.b.key"]


def _spec(disposition=None) -> PipelineSpec:
    return PipelineSpec(
        name="t",
        source="sample",
        config={"n_customers": 1},
        write_disposition=disposition,
    )


def test_check_merge_keys_passes_when_resources_declare_a_key() -> None:
    import dlt  # noqa: PLC0415

    @dlt.source(name="s")
    def src():
        @dlt.resource(name="keyed", primary_key="id", write_disposition="merge")
        def keyed():
            yield {"id": 1}

        return (keyed,)

    check_merge_keys(_spec(), src())


def test_check_merge_keys_rejects_a_keyless_merge() -> None:
    """The trap: dlt does NOT raise here, it silently stages an append.

    The load succeeds, the logs stay green, raise_on_failed_jobs() passes, and rows
    accumulate on every run.
    """
    import dlt  # noqa: PLC0415

    @dlt.source(name="s")
    def src():
        @dlt.resource(name="keyless", write_disposition="merge")
        def keyless():
            yield {"id": 1}

        return (keyless,)

    with pytest.raises(RuntimeError, match="keyless"):
        check_merge_keys(_spec(), src())


def test_check_merge_keys_exempts_scd2() -> None:
    """scd2 tracks history by row hash and needs no declared key."""
    import dlt  # noqa: PLC0415

    @dlt.source(name="s")
    def src():
        @dlt.resource(name="snap")
        def snap():
            yield {"id": 1}

        return (snap,)

    check_merge_keys(_spec({"disposition": "merge", "strategy": "scd2"}), src())


def test_check_merge_keys_ignores_non_merge_dispositions() -> None:
    import dlt  # noqa: PLC0415

    @dlt.source(name="s")
    def src():
        @dlt.resource(name="keyless")
        def keyless():
            yield {"id": 1}

        return (keyless,)

    check_merge_keys(_spec("append"), src())
    check_merge_keys(_spec("replace"), src())


def test_check_merge_keys_only_judges_selected_resources() -> None:
    """Reads .resources.selected, never .resources.

    On a narrowed source the full mapping still lists every declared resource, so
    iterating it would fail a run over a resource that is not going to load.
    """
    import dlt  # noqa: PLC0415

    @dlt.source(name="s")
    def src():
        @dlt.resource(name="keyed", primary_key="id", write_disposition="merge")
        def keyed():
            yield {"id": 1}

        @dlt.resource(name="keyless", write_disposition="merge")
        def keyless():
            yield {"id": 1}

        return keyed, keyless

    # The whole source is a genuine offender.
    with pytest.raises(RuntimeError, match="keyless"):
        check_merge_keys(_spec(), src())

    # Narrowed to the well-formed resource, it must pass.
    check_merge_keys(_spec(), src().with_resources("keyed"))


def test_pipeline_level_disposition_overrides_the_resource() -> None:
    """A spec-level disposition wins, because that is what pipeline.run() does with it.

    So a resource declaring `append` still has to be judged as a merge when the spec
    forces merge on the whole source.
    """
    import dlt  # noqa: PLC0415

    @dlt.source(name="s")
    def src():
        @dlt.resource(name="keyless", write_disposition="append")
        def keyless():
            yield {"id": 1}

        return (keyless,)

    check_merge_keys(_spec(), src())  # no override, resource keeps append
    with pytest.raises(RuntimeError, match="keyless"):
        check_merge_keys(_spec("merge"), src())
