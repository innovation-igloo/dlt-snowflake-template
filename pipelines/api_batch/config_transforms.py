"""rest_api config transforms. The shape of a rest_api config lives here, not in common.

Two transforms, both operating on the `resources` list that a rest_api config declares:

    apply_constants  turn a resource's `constants` mapping into a dlt processing step
    apply_params     merge --param overrides into a resource's endpoint params

Neither belongs in pipelines/common/: `resources[].endpoint.params` is rest_api's shape
and has no equivalent in a sql_database config. Keeping them here is what lets
common/runner.py stay free of any knowledge of source types.
"""

from __future__ import annotations

import copy
from collections.abc import Callable
from typing import Any


# ---------------------------------------------------------------------------
# constants
#
# `constants` is THIS REPO'S key, not dlt's. It exists because an API can filter on a
# field it does not return: an endpoint may take a `status` query parameter and omit it
# from every row, so several resources sharing one table would be indistinguishable once
# loaded.
#
# It MUST be removed before the config reaches dlt. dlt validates a resource against a
# TypedDict and rejects anything it does not declare, so leaving the key in place fails
# the whole source with a message about unexpected fields.
# ---------------------------------------------------------------------------


def _constant_stamper(constants: dict[str, Any]) -> Callable[[dict[str, Any]], dict[str, Any]]:
    """Return a row mapper that adds *constants* to every row.

    A FACTORY RATHER THAN AN INLINE LAMBDA, and that is the whole point of it. A lambda
    written inside the loop below would close over the loop variable, so every resource
    would stamp the LAST resource's values. Nothing raises; the rows are simply wrong.
    Binding here gives each resource its own captured value.
    """

    def stamp(row: dict[str, Any]) -> dict[str, Any]:
        return {**row, **constants}

    return stamp


def apply_constants(cfg: dict[str, Any]) -> None:
    """Convert each resource's `constants` mapping into a dlt processing step, in place.

    Mutates *cfg* deliberately: the caller passes the tree returned by resolve_secrets,
    which is already a fresh copy, so the registry is never touched.
    """
    for entry in cfg.get("resources") or []:
        if not isinstance(entry, dict):
            continue
        constants = entry.pop("constants", None)
        if not constants:
            continue

        steps = list(entry.get("processing_steps") or [])
        steps.append({"map": _constant_stamper(constants)})
        entry["processing_steps"] = steps


# ---------------------------------------------------------------------------
# params
# ---------------------------------------------------------------------------


def apply_params(
    config: dict[str, Any], targets: dict[str, dict[str, Any]]
) -> dict[str, Any]:
    """Return a copy of *config* with each target's params merged into its endpoint.

    *targets* maps a resource name to the parameters to set on it; every name must
    already be resolved (no None keys).

    DEEP-COPIED rather than edited in place. Registry files share nested structures
    through YAML anchors, so two pipelines can hold the *same* dict object; mutating one
    would change the other. Nothing else writes to a spec's config, and this must not be
    the first thing that does.

    Merged at the resource level, which wins over `resource_defaults`, so an override
    beats the registry value while leaving the rest of the endpoint intact.
    """
    updated: dict[str, Any] = copy.deepcopy(config)
    remaining = dict(targets)

    for entry in updated.get("resources") or []:
        if not isinstance(entry, dict):
            continue
        params = remaining.pop(entry.get("name"), None)
        if params is None:
            continue

        # `endpoint` may be written as a bare path string; promote it before merging.
        endpoint = entry.get("endpoint")
        if isinstance(endpoint, str):
            endpoint = {"path": endpoint}
        elif not isinstance(endpoint, dict):
            endpoint = {}
        entry["endpoint"] = endpoint

        endpoint["params"] = {**(endpoint.get("params") or {}), **params}

    if remaining:
        raise ValueError(
            f"--param targets resource(s) {', '.join(sorted(remaining))}, which this "
            "pipeline's config does not declare. Check the names against the registry."
        )

    return updated
