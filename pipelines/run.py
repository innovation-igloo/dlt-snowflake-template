"""Generic dlt pipeline runner. The single entry point for every pipeline.

    python -m pipelines.run <name>        # run one pipeline by name
    python -m pipelines.run --group G     # run every pipeline in group G
    python -m pipelines.run --all         # run every pipeline sequentially
    python -m pipelines.run --list        # print the registry and exit

WHY A DISPATCHER RATHER THAN A PER-PACKAGE ENTRY POINT
    Runner packages are split by source type (api_batch, db_batch), but nothing that
    *calls* a pipeline knows or should know which package owns it:

        the SPCS image     has one ENTRYPOINT for every pipeline it will ever run
        a Snowflake Task   passes a pipeline name and nothing else
        the Makefile       takes NAME= from a person who should not have to care

    So the name is the only input, and something has to map it to a builder. This
    module is that mapping and nothing more: it asks each package which source types it
    claims, and hands the spec to the one that claims this pipeline's source.

    The upside is that adding a runner package changes one tuple in
    pipelines/common/models.py and leaves the image, the Task DDL and the Makefile
    alone. That is the property worth protecting, because those are the three places a
    change is most expensive: a Dockerfile edit needs an image rebuild and a Task DDL
    edit needs a re-apply.

CONFIG SOURCE (CONTROL PLANE)
    Specs are read from DLT_DB.OPS.PIPELINE_REGISTRY in Snowflake/SPCS, and from every
    package's registries/*.yml for local dev. DLT_REGISTRY_SOURCE selects:
      * "auto"  (default) -> table when an SPCS session token is mounted, else YAML
      * "table" -> always read the registry table
      * "yaml"  -> always read the registry files
    This keeps the image config-agnostic: adding a pipeline is an INSERT into the
    table, not an image rebuild.

AUTH
    * In-Snowflake (SPCS): the Snowflake destination uses the ambient OAuth session
      token. Set dlt credentials via env in the SPCS spec; no secrets in the image.
    * External (laptop / CI): key-pair or password via .dlt/secrets.toml.

OVERRIDES
    DLT_DESTINATION overrides each spec's `destination` (the smoke test sets duckdb).
    DLT_DATASET overrides the target schema for one run (dev runs set an isolated
    per-developer schema such as DEV_TONY).
"""

from __future__ import annotations

import importlib
import sys
from typing import Any

from pipelines.common.models import REGISTRY_PACKAGES, PipelineSpec, load_all_registries
from pipelines.common.runner import cli

# Runner packages are addressed by module path, built from the same tuple the registry
# loader uses, so the two cannot disagree about which packages exist.
_RUNNER_MODULES: tuple[str, ...] = tuple(
    f"pipelines.{package}.run" for package in REGISTRY_PACKAGES
)


def _builders() -> dict[str, tuple[Any, Any]]:
    """Map every claimed source type to (build_source, apply_params) of its package.

    Built on demand rather than at import time so that a broken or partially installed
    package surfaces when it is used rather than when this module is imported, which
    matters because generate_tasks.py imports nothing from here but CI imports this
    module to prove it loads.

    A source claimed by two packages is an error rather than a last-one-wins, because
    silently picking one would make the dispatch depend on tuple order.

    `apply_params` is optional: a package that cannot express query parameters simply
    does not define it, and --param then fails with a clear message naming the source
    rather than silently doing nothing.
    """
    builders: dict[str, tuple[Any, Any]] = {}
    for module_name in _RUNNER_MODULES:
        module = importlib.import_module(module_name)
        applier = getattr(module, "apply_params", None)
        for source in module.SUPPORTED_SOURCES:
            if source in builders:
                raise ValueError(
                    f"source '{source}' is claimed by more than one runner package; "
                    f"{module_name} and an earlier package both list it in "
                    "SUPPORTED_SOURCES"
                )
            builders[source] = (module.build_source, applier)
    return builders


def _lookup(spec: PipelineSpec) -> tuple[Any, Any]:
    builders = _builders()
    try:
        return builders[spec.source]
    except KeyError:
        raise ValueError(
            f"pipeline '{spec.name}': no runner package claims source "
            f"'{spec.source}'. Known sources: {', '.join(sorted(builders))}"
        ) from None


def build_source(spec: PipelineSpec) -> Any:
    """Dispatch to the runner package that claims *spec.source*."""
    builder, _ = _lookup(spec)
    return builder(spec)


def apply_params(
    spec: PipelineSpec, targets: dict[str, dict[str, Any]]
) -> dict[str, Any]:
    """Dispatch parameter application to the package that claims *spec.source*.

    Keyed on the source rather than picking whichever package happens to offer the hook:
    config shapes differ per package, so applying rest_api's transform to another
    package's config would either raise or, worse, quietly do nothing.
    """
    _, applier = _lookup(spec)
    if applier is None:
        raise ValueError(
            f"pipeline '{spec.name}': source '{spec.source}' does not support --param "
            "overrides"
        )
    return applier(spec, targets)


def main(argv: list[str] | None = None) -> int:
    """CLI entry point. Returns 0 on full success, 1 if any pipeline failed."""
    return cli(
        prog="pipelines.run",
        description="Run dlt pipelines registered in any package's registries/.",
        build_source=build_source,
        registry_source=load_all_registries,
        apply_params=apply_params,
        argv=argv,
    )


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
