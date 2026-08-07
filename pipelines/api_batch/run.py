"""REST API and in-code sources: builds dlt sources for the `rest_api` flow.

WHAT THIS PACKAGE OWNS
    Two things, and deliberately nothing else:
        SUPPORTED_SOURCES   the source types it claims
        build_source(spec)  a dlt source object built from a registry entry

    Secret resolution, execution, run recording, registry selection and the CLI all
    live in pipelines.common.runner, because none of them differ by source type. This
    package must never import from a sibling runner package.

USAGE
    Normally you do not call this module directly. `pipelines/run.py` is the entry
    point, and it dispatches to whichever package claims the pipeline's source, so a
    caller only ever needs a pipeline name:

        python -m pipelines.run <name>

    The package-scoped CLI below exists for working on one flow in isolation, mostly
    to answer "what does THIS package own":

        python -m pipelines.api_batch.run --list

    Note it reads only this package's registries/ directory, so a name belonging to
    db_batch is genuinely not found rather than silently delegated.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from pipelines.api_batch.config_transforms import apply_constants
from pipelines.api_batch.config_transforms import apply_params as _apply_params_to_config
from pipelines.common.models import PipelineSpec
from pipelines.common.runner import cli, resolve_secrets, resolve_tokens, token_values

log = logging.getLogger("dlt_pipeline")

# Source types this package claims. tests/test_packages.py asserts that the packages'
# sets partition models.ALL_SOURCES exactly, so a source cannot be claimed twice or
# forgotten.
#
# `sample` lives here rather than in its own package because it is an in-code generator
# with no external dependency, and its job is to be the first thing you run, which is
# the api_batch path.
SUPPORTED_SOURCES: tuple[str, ...] = ("rest_api", "sample")

# Resolved relative to this file so the loader works from any working directory.
REGISTRY_DIR: Path = Path(__file__).with_name("registries")


def build_source(spec: PipelineSpec) -> Any:
    """Construct a dlt source object from a registry entry, dispatching on `source`.

    Every import is deferred into its branch so that importing this module stays cheap
    and dependency-free. The dispatcher imports every runner package to ask which
    sources it claims, and it must not pay for a driver it will not use.

    EVERY SOURCE MUST HAVE ITS OWN SCHEMA NAME, which is why `name` is passed explicitly
    below. A dlt source is named after the function that declares it, so every rest_api
    pipeline in this repo would otherwise produce a schema called `rest_api`.

    Two pipelines sharing a schema name in one dataset is not a SQL-level conflict, but
    the destination looks a stored schema up BY NAME with no notion of which pipeline
    wrote it, and takes the most recent. A pipeline whose local working directory does
    not hold its schema restores it from the destination, so it can adopt another
    pipeline's table definitions and then keep evolving them. A fresh working directory
    is every SPCS run, so this is a live hazard rather than a theoretical one. dlt guards
    pipeline identity for state; it does not do so for schemas.

    Registry names are unique across every package, which makes spec.name the natural
    schema name. This does NOT change the target dataset: a schema-name suffix is only
    appended to non-default schemas within one pipeline, and each pipeline here has
    exactly one source.
    """
    cfg: dict[str, Any] = resolve_secrets(spec.config)

    if spec.source == "rest_api":
        from dlt.sources.rest_api import rest_api_source  # noqa: PLC0415

        tokens = token_values()
        cfg = resolve_tokens(cfg, tokens)
        # Logged because a wrong resolved value is invisible afterwards: the run
        # succeeds, the row counts look ordinary, and only a query over the loaded data
        # would show it.
        log.info("resolved runtime tokens: %s", tokens)
        apply_constants(cfg)
        return rest_api_source(cfg, name=spec.name)

    if spec.source == "sample":
        # Zero-dependency in-code generator; works locally and inside SPCS (no
        # external source, no secret). See pipelines/api_batch/sample_source.py.
        from pipelines.api_batch.sample_source import sample_source  # noqa: PLC0415

        return sample_source(
            n_customers=cfg.get("n_customers", 5),
            n_orders=cfg.get("n_orders", 5),
        )

    # validate() guards this; this branch is a defensive fallback.
    raise ValueError(f"unhandled source type: {spec.source!r}")


def apply_params(
    spec: PipelineSpec, targets: dict[str, dict[str, Any]]
) -> dict[str, Any]:
    """Merge --param overrides into this pipeline's rest_api config.

    Takes the spec rather than the bare config so the dispatcher in pipelines/run.py can
    route by source type. The actual transform lives in config_transforms.
    """
    return _apply_params_to_config(spec.config, targets)


def main(argv: list[str] | None = None) -> int:
    return cli(
        prog="pipelines.api_batch.run",
        description="Run REST API dlt pipelines declared in api_batch/registries/.",
        build_source=build_source,
        registry_path=REGISTRY_DIR,
        supported=SUPPORTED_SOURCES,
        apply_params=apply_params,
        argv=argv,
    )


if __name__ == "__main__":
    raise SystemExit(main())
