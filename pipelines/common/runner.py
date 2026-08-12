"""Execution machinery shared by every runner package.

WHY THIS IS NOT IN A RUNNER PACKAGE
    Nothing here dispatches on a source type, so nothing here belongs to `api_batch`
    or `db_batch`. Secret resolution, the pipeline execution wrapper, the registry-mode
    switch and the CLI are identical whichever kind of source is being loaded. Kept in
    one place, a package is reduced to the only thing that actually differs: which
    sources it claims, and how it builds them.

    This is the same rule `pipelines.common` already applied to observability and the
    Snowflake session, now covering three siblings instead of two. No package may
    import from a sibling package.

CONTENTS
    1. Secrets ........ SECRET_PREFIX, iter_secret_refs, resolve_secrets
    2. Tokens ......... token_values, resolve_tokens
    3. Params ......... parse_params
    4. Preflight ...... check_secrets, check_merge_keys
    5. Execution ...... run_pipeline
    6. Selection ...... registry_mode, resolve_specs
    7. CLI ............ cli

WHAT A PACKAGE PROVIDES
    A runner package supplies two things and gets everything else from here:
        SUPPORTED_SOURCES   the source types it claims
        build_source(spec)  a dlt source object built from a registry entry

    It may optionally supply one more:
        apply_params(config, targets)  merge --param overrides into its config shape

    apply_params is optional because the shape of a config is the package's business.
    Query parameters live at `resources[].endpoint.params` in a rest_api config and have
    no equivalent in a sql_database one, so a package that cannot express them simply
    does not offer the hook and the CLI rejects --param for it.
"""

from __future__ import annotations

import argparse
import logging
import os
from collections.abc import Callable
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import dlt

from pipelines.common.models import PipelineSpec, load_registry
from pipelines.common.observability import configure_logging, record_run

# Module-level logger used before a per-pipeline adapter is available.
log = logging.getLogger("dlt_pipeline")

# A callable that turns a registry entry into a dlt source object.
SourceBuilder = Callable[[PipelineSpec], Any]

# A callable returning a new config with --param overrides merged in. Takes the spec
# rather than the bare config so the dispatcher can route by source type.
ParamApplier = Callable[[PipelineSpec, dict[str, dict[str, Any]]], dict[str, Any]]


# ---------------------------------------------------------------------------
# 1. Secrets
# ---------------------------------------------------------------------------

# Any string value prefixed with this marker is a reference into dlt secrets;
# everything else is passed through as a literal value.
# Example: credentials: "secret:sources.pg_public.credentials"
SECRET_PREFIX: str = "secret:"


def iter_secret_refs(obj: Any) -> Any:
    """Yield every 'secret:<path>' reference found in a config tree, as bare paths."""
    if isinstance(obj, dict):
        for value in obj.values():
            yield from iter_secret_refs(value)
    elif isinstance(obj, list):
        for value in obj:
            yield from iter_secret_refs(value)
    elif isinstance(obj, str) and obj.startswith(SECRET_PREFIX):
        yield obj[len(SECRET_PREFIX):]


def resolve_secrets(obj: Any) -> Any:
    """Walk a config tree; replace 'secret:<path>' strings with dlt.secrets values."""
    if isinstance(obj, dict):
        return {k: resolve_secrets(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [resolve_secrets(v) for v in obj]
    if isinstance(obj, str) and obj.startswith(SECRET_PREFIX):
        return dlt.secrets[obj[len(SECRET_PREFIX):]]
    return obj


# ---------------------------------------------------------------------------
# 2. Tokens
#
# Runtime tokens a registry value may contain, substituted before dlt ever sees the
# config, so a resource reads as declarative YAML but still knows what day it is.
#
# WHY THIS EXISTS
#     A Snowflake Task passes no arguments. Any endpoint scoped to a moving window
#     therefore has to get the date from somewhere, and the only place left is the config
#     itself.
#
#     The alternative, a literal date in the registry, works until nobody remembers to
#     change it. Then every nightly load reports success while re-fetching a window that
#     closed months ago, which is the exact failure this repo exists to make impossible.
#
#     A backfill still wins: --param merges into endpoint params AFTER this runs, so
#     `--param since=2024-01-01` overwrites a resolved token the same way it overwrites
#     a literal.
#
# The table is deliberately fixed rather than user-extensible. Adding a token means
# editing this file and rebuilding the image, which is the opposite of "a pipeline is
# data, not code"; if that becomes a real constraint, the answer is a registry-declared
# token block, not a longer hardcoded list. All values are UTC.
# ---------------------------------------------------------------------------


def token_values(now: datetime | None = None) -> dict[str, Any]:
    """Resolve the token table. Called per run, so the date is read at run time.

    *now* is injectable so tests do not depend on the clock.
    """
    moment = now or datetime.now(timezone.utc)
    today = moment.date()
    return {
        "{today}": today.isoformat(),
        "{yesterday}": (today - timedelta(days=1)).isoformat(),
        "{current_year}": str(today.year),
        "{current_month}": today.strftime("%Y-%m"),
    }


def resolve_tokens(obj: Any, tokens: dict[str, Any]) -> Any:
    """Return *obj* with any string equal to a known token replaced by its value.

    Exact matches only, not substrings. A token is a whole parameter value, and partial
    substitution would turn an unrelated string containing braces into something
    silently different. Note rest_api's own `{incremental.start_value}` placeholder is
    left alone precisely because it is not in the table.
    """
    if isinstance(obj, dict):
        return {k: resolve_tokens(v, tokens) for k, v in obj.items()}
    if isinstance(obj, list):
        return [resolve_tokens(v, tokens) for v in obj]
    if isinstance(obj, str) and obj in tokens:
        return tokens[obj]
    return obj


# ---------------------------------------------------------------------------
# 3. Params
#
# A registry entry pins the params an endpoint is normally called with. Backfills want
# to vary one of them for a single run, and editing YAML to do that means a commit per
# backfill and a registry that no longer describes the steady state.
#
# Two rules that are easy to get wrong:
#
#   Values stay STRINGS. Query parameters are strings on the wire whatever type they
#   started as, so there is nothing to coerce and therefore no coercion bug to have.
#
#   A REPEATED KEY ACCUMULATES rather than overwriting. `ids[]=1 ids[]=2` is one filter
#   with two values, which is what the trailing-bracket convention means. A plain dict
#   would keep only the last and silently narrow the backfill.
#
# Brackets belong in the key, exactly as the API spells them. Many APIs IGNORE an unknown
# parameter name rather than rejecting it, so a misnamed filter appears to work and
# every row comes back. (A known name with the wrong type usually does get a 400, so
# mistyping is loud; misnaming is not.)
#
# WHICH RESOURCE A PARAMETER LANDS ON
#     Plain      KEY=VALUE   -> the single selected resource
#     Qualified  RES:KEY=VAL -> that named resource, whatever is selected
#
# The qualified form exists for parent-child pipelines, where a child is fetched one
# parent record at a time. Narrowing such a run means filtering the PARENT; put the
# filter on the child and nothing happens, because by then the request is already about
# one specific record.
# ---------------------------------------------------------------------------


def parse_params(raw: list[str]) -> dict[str | None, dict[str, Any]]:
    """Group 'KEY=VALUE' and 'RESOURCE:KEY=VALUE' items by their target resource.

    Returns {resource_name_or_None: {param: value}}. The None key holds unqualified
    parameters, which the caller binds to whichever single resource was selected.
    """
    targets: dict[str | None, dict[str, Any]] = {}

    for item in raw:
        # First '=' only, so a value may itself contain '='.
        key, sep, value = item.partition("=")
        if not sep or not key:
            raise ValueError(
                f"--param must be KEY=VALUE, got '{item}'. For an array parameter keep "
                "the brackets, e.g. --param 'ids[]=1'."
            )

        # A colon before the '=' names the resource. Split on the FIRST colon only:
        # parameter values routinely contain them, but by here the value is already
        # separated off, and a parameter NAME containing a colon is not a thing.
        resource, sep_colon, param = key.partition(":")
        if not sep_colon:
            resource, param = None, key
        elif not resource or not param:
            raise ValueError(
                f"--param '{item}' has an empty resource or parameter name. The "
                "qualified form is RESOURCE:KEY=VALUE, e.g. --param 'issues:state=all'."
            )

        params = targets.setdefault(resource, {})
        if param not in params:
            params[param] = value
        elif isinstance(params[param], list):
            params[param].append(value)
        else:
            params[param] = [params[param], value]

    return targets


# ---------------------------------------------------------------------------
# 4. Preflight
#
# Fail before moving data, not twenty lines deep inside dlt. Both checks exist because
# their failure mode is silent or misattributed, which costs far more time than an
# outright error.
#
# They run at two different moments, and the order is forced: secrets are resolved
# INSIDE build_source, so a missing one raises there before any later check could run.
# Hence secrets first, then build, then hints.
# ---------------------------------------------------------------------------


def check_secrets(spec: PipelineSpec) -> None:
    """Verify every `secret:` reference in the config resolves.

    Without this the first missing key raises mid-build and only that one is reported.
    Collecting them all means one round trip instead of one per credential.
    """
    missing: list[str] = []
    for path in iter_secret_refs(spec.config):
        try:
            dlt.secrets[path]
        except Exception:  # noqa: BLE001 -- any lookup failure means "not usable"
            missing.append(path)

    if missing:
        raise RuntimeError(
            f"pipeline '{spec.name}': missing secret(s): {', '.join(sorted(set(missing)))}. "
            "Set them locally in .dlt/secrets.toml, or in SPCS bind a Snowflake SECRET to "
            "the matching env var (dots uppercased to double underscores, e.g. "
            "sources.my_api.token -> SOURCES__MY_API__TOKEN)."
        )


def check_merge_keys(spec: PipelineSpec, source: Any) -> None:
    """Refuse to run a `merge` resource that has nothing to merge on.

    dlt DOES NOT RAISE in this situation. It falls back to a staged append, so the load
    succeeds, the logs stay green, raise_on_failed_jobs() passes, and rows silently
    accumulate on every run. The duplicates surface downstream, far from the cause.

    Effective disposition is `spec.write_disposition or the resource's own`. A spec that
    sets one wins, because that is what pipeline.run() does with it; a spec that leaves
    it unset lets each resource keep its own.

    scd2 is exempt: it tracks history by row hash and needs no declared key.

    Reads `.resources.selected`, NEVER `.resources`. On a source narrowed by
    with_resources() the full `.resources` mapping still lists every resource the source
    declares, so iterating it would validate resources that are not going to load.
    `.selected` is the only view that answers "what will actually run".
    """
    offenders: list[str] = []

    for res_name, res in source.resources.selected.items():
        schema = res.compute_table_schema()
        disposition: Any = spec.write_disposition or schema.get("write_disposition")

        # A disposition may be a plain string or {"disposition": ..., "strategy": ...}.
        # The two forms put the strategy in different places, and reading only the dict
        # would report a resource that HAS a strategy as having none:
        #   pipeline-level dict -> still nested, because the spec is passed through raw
        #   resource-level      -> dlt has already resolved it onto the table schema as
        #                          `x-merge-strategy`, leaving write_disposition a bare
        #                          string
        if isinstance(disposition, dict):
            strategy = disposition.get("strategy")
            disposition = disposition.get("disposition")
        else:
            strategy = schema.get("x-merge-strategy")

        if disposition != "merge" or strategy == "scd2":
            continue

        columns: dict[str, Any] = schema.get("columns") or {}
        has_key = any(c.get("primary_key") or c.get("merge_key") for c in columns.values())
        if not has_key:
            offenders.append(res_name)

    if offenders:
        raise RuntimeError(
            f"pipeline '{spec.name}': write_disposition is 'merge' but resource(s) "
            f"{', '.join(sorted(offenders))} declare no primary_key or merge_key. "
            "dlt would silently append instead of merging, duplicating rows on every "
            "run. Declare a key, use the scd2 strategy, or set write_disposition to "
            "'append' or 'replace' if that is what you actually want."
        )


# ---------------------------------------------------------------------------
# 5. Execution
#
# A pipeline is the unit of scheduling, but not necessarily the unit of work. One
# registry entry can hold several resources, and `resources` narrows a run to a subset:
# backfilling one endpoint should not re-run its neighbours, and debugging one should
# not mean waiting through the others.
#
# The filter is recorded alongside the run, because a partial run that reports itself as
# a whole-pipeline run is exactly the kind of quiet misreporting the preflight checks
# exist to prevent.
# ---------------------------------------------------------------------------


def run_pipeline(
    spec: PipelineSpec,
    build_source: SourceBuilder,
    resources: list[str] | None = None,
    params: dict[str, dict[str, Any]] | None = None,
    apply_params: ParamApplier | None = None,
) -> None:
    """Execute a single pipeline end-to-end and record the outcome in OPS._DLT_RUNS.

    *build_source* is passed in rather than imported so this function stays free of any
    knowledge of source types. The dispatcher supplies the cross-package builder; a
    package-scoped CLI supplies its own.

    *resources* limits the run to those resource names. Omitted (the default) runs every
    resource the source declares. An unknown name is dlt's error to raise, and it names
    the available resources, so it is not re-validated here.

    *params* maps a resource name to query parameters to override on it, for a backfill
    that should not become a registry edit. Names are already resolved by the CLI, so a
    parent resource can be targeted while a child is the one selected. Applying them
    needs *apply_params*, since the config shape belongs to the package.
    """
    pipeline_log = configure_logging(spec.name)

    destination: str = os.environ.get("DLT_DESTINATION") or spec.destination

    # DLT_DATASET overrides the target schema for a single run without touching
    # the registry. Dev-in-Snowflake runs set it to an isolated per-developer
    # schema (e.g. DEV_TONY); prod runs leave it unset and use spec.dataset_name.
    dataset: str = os.environ.get("DLT_DATASET") or spec.dataset_name

    pipeline_log.info(
        "starting pipeline (source=%s, destination=%s, dataset=%s, disposition=%s, "
        "resources=%s, params=%s)",
        spec.source,
        destination,
        dataset,
        spec.write_disposition,
        ",".join(resources) if resources else "all",
        params or "none",
    )

    pipeline = dlt.pipeline(
        pipeline_name=spec.name,
        destination=destination,
        dataset_name=dataset,
    )

    try:
        # Preflight before any data moves. See section 4 for why the order is fixed.
        check_secrets(spec)

        # Overrides go in before the source is built, since the params live in the config
        # the builder reads. `replace` yields a new spec, so the registry copy this run
        # was handed stays untouched for anything reading it afterwards.
        if params:
            if apply_params is None:
                raise RuntimeError(
                    f"pipeline '{spec.name}': --param was given but the runner package "
                    f"for source '{spec.source}' does not support parameter overrides"
                )
            spec = replace(spec, config=apply_params(spec, params))

        source = build_source(spec)

        # Narrow BEFORE the hint check, so the check only judges resources that are
        # going to load. with_resources() returns a new source and leaves this one
        # alone; unknown names raise here, naming what is available.
        if resources:
            source = source.with_resources(*resources)

        check_merge_keys(spec, source)

        # Pass write_disposition ONLY when the spec actually sets one. dlt applies it to
        # EVERY resource in the source, so sending a value unconditionally would
        # overwrite per-resource dispositions and make mixed pipelines impossible.
        # Absent means "let each resource keep its own".
        run_kwargs: dict[str, Any] = {}
        if spec.write_disposition:
            run_kwargs["write_disposition"] = spec.write_disposition

        info = pipeline.run(source, **run_kwargs)
        # dlt does not fail loudly on a partial job failure unless asked to.
        info.raise_on_failed_jobs()

        row_counts: dict[str, Any] = (
            dict(pipeline.last_trace.last_normalize_info.row_counts)
            if pipeline.last_trace
            else {}
        )

        pipeline_log.info("load complete: %s", info)
        if row_counts:
            pipeline_log.info("row counts: %s", row_counts)

        load_id: str | None = info.loads_ids[0] if info.loads_ids else None
        record_run(
            spec,
            status="ok",
            load_id=load_id,
            row_counts=row_counts,
            resources=resources,
            params=params,
        )

    except Exception as exc:
        # A preflight failure is recorded like any other, so a run that never started is
        # still visible in _DLT_RUNS rather than leaving a silent gap.
        record_run(
            spec,
            status="failed",
            load_id=None,
            row_counts=None,
            error=str(exc),
            resources=resources,
            params=params,
        )
        raise


# ---------------------------------------------------------------------------
# 6. Selection
# ---------------------------------------------------------------------------


def registry_mode() -> str:
    """Return 'table' or 'yaml' based on DLT_REGISTRY_SOURCE (default: auto).

    In 'auto' mode the table wins when running inside SPCS (session token
    mounted) and YAML is used everywhere else.
    """
    mode = os.environ.get("DLT_REGISTRY_SOURCE", "auto").lower()
    if mode == "auto":
        from pipelines.common.snowflake_session import in_spcs  # noqa: PLC0415

        return "table" if in_spcs() else "yaml"
    if mode not in ("table", "yaml"):
        raise ValueError(f"DLT_REGISTRY_SOURCE must be auto|table|yaml, got '{mode}'")
    return mode


def resolve_specs(
    args: argparse.Namespace,
    *,
    registry_source: Callable[[], Any],
    supported: tuple[str, ...] | None = None,
) -> list[PipelineSpec]:
    """Return the specs selected by *args*, reading from the table or YAML.

    Selection semantics are identical across both backends:
      --all / --list -> every (enabled) pipeline
      --group G      -> every (enabled) pipeline in group G
      <name>         -> the single pipeline named <name>

    *registry_source* is a zero-argument callable returning a Registry, so the caller
    decides whether that is one package's directory or every package's.
    """
    mode = registry_mode()
    log.info("resolving pipeline specs from %s", mode)

    if mode == "table":
        from pipelines.common import registry_store  # noqa: PLC0415

        if args.all or args.list:
            return registry_store.get_all(supported=supported)
        if args.group:
            return registry_store.get_by_group(args.group, supported=supported)
        return [registry_store.get_spec(args.name, supported=supported)]

    registry = registry_source()
    if args.all or args.list:
        return registry.pipelines
    if args.group:
        return registry.by_group(args.group)
    return [registry.get(args.name)]


# ---------------------------------------------------------------------------
# 7. CLI
#
# Exit code 0 only when every selected pipeline succeeded.
# ---------------------------------------------------------------------------


def parse_args(
    prog: str, description: str, argv: list[str], *, allow_params: bool = True
) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog=prog, description=description)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("name", nargs="?", help="name of the pipeline to run")
    group.add_argument("--group", metavar="G", help="run every pipeline in group G")
    group.add_argument("--all", action="store_true", help="run every pipeline sequentially")
    group.add_argument("--list", action="store_true", help="print the registry and exit")
    parser.add_argument(
        "--resource",
        action="append",
        metavar="R",
        help="run only this resource of the named pipeline (repeat for several)",
    )
    if allow_params:
        parser.add_argument(
            "--param",
            action="append",
            metavar="[RES:]K=V",
            help=(
                "override a query parameter. Unqualified it applies to the selected "
                "resource; RESOURCE:KEY=VALUE names its target (repeat for several)"
            ),
        )
    args = parser.parse_args(argv)
    if not allow_params:
        args.param = None

    # A resource filter only means something against one known source. Applied across
    # --group or --all it would demand every pipeline declare that resource, and fail on
    # the first that does not.
    if args.resource and not args.name:
        parser.error("--resource applies to a single pipeline: pass a pipeline name with it")

    if args.param and not args.name:
        parser.error("--param applies to a single pipeline: pass a pipeline name with it")

    # An UNQUALIFIED param has to be bound to something, and the only unambiguous
    # something is a single selected resource. With several selected there is no way to
    # say which one it belongs to, and applying it to all of them would be a guess that
    # silently changes what the others fetch. A qualified param names its own target and
    # so needs none of this.
    unqualified = [p for p in (args.param or []) if ":" not in p.partition("=")[0]]
    if unqualified and len(args.resource or []) != 1:
        parser.error(
            "an unqualified --param needs exactly one --resource so its target is clear; "
            "otherwise name it, as in --param 'issues:state=all'"
        )

    return args


def cli(
    *,
    prog: str,
    description: str,
    build_source: SourceBuilder,
    registry_source: Callable[[], Any] | None = None,
    registry_path: Path | str | None = None,
    supported: tuple[str, ...] | None = None,
    apply_params: ParamApplier | None = None,
    argv: list[str] | None = None,
) -> int:
    """Shared entry point. Returns 0 on full success, 1 if any pipeline failed.

    Give either *registry_source* (a callable returning a Registry) or *registry_path*
    (a directory or file to load). A package passes its own path plus its own
    *supported* set; the dispatcher passes the merged, cross-package source.

    *apply_params* enables --param. A package that cannot express query parameters omits
    it, and the flag is then not offered at all rather than accepted and ignored.
    """
    logging.basicConfig(
        level=os.environ.get("LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )

    if registry_source is None:
        if registry_path is None:
            raise ValueError("cli() needs registry_source or registry_path")
        path = registry_path

        def registry_source() -> Any:
            return load_registry(path, supported=supported)

    import sys  # noqa: PLC0415 -- only needed for the default argv

    args = parse_args(
        prog,
        description,
        sys.argv[1:] if argv is None else argv,
        allow_params=apply_params is not None,
    )
    specs = resolve_specs(args, registry_source=registry_source, supported=supported)

    if args.list:
        for p in specs:
            print(
                f"{p.name:<24} source={p.source:<14} "
                f"schedule={str(p.schedule):<18} group={p.group}"
            )
        return 0

    if args.group and not specs:
        log.error("no pipelines in group '%s'", args.group)
        return 1

    # Parsed once, up front: a malformed --param should be a usage error before any
    # pipeline starts, not a failure recorded halfway through a batch. Unqualified params
    # are bound here to the one selected resource, so run_pipeline only ever sees real
    # resource names.
    params: dict[str, dict[str, Any]] | None = None
    if args.param:
        try:
            parsed = parse_params(args.param)
        except ValueError as exc:
            log.error("%s", exc)
            return 1
        default = (args.resource or [None])[0]
        params = {(name or default): values for name, values in parsed.items()}

    failures = 0
    for spec in specs:
        try:
            run_pipeline(
                spec,
                build_source,
                resources=args.resource,
                params=params,
                apply_params=apply_params,
            )
        except Exception:  # noqa: BLE001 -- one bad pipeline must not kill the batch
            # extra= puts the pipeline in RECORD_ATTRIBUTES, not just in the message
            # text. This is the row you most want to filter by pipeline, and without it
            # the module logger's '-' placeholder wins and the parse in sql/ops/05
            # NULLIFs it away, leaving the failure unattributable.
            log.exception("pipeline '%s' failed", spec.name, extra={"pipeline": spec.name})
            failures += 1

    return 1 if failures else 0
