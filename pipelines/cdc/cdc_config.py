"""Typed model and loader for pipelines/cdc/config/registry.yml.

Peer to pipelines/common/models.py, but for the CDC + Snowpipe Streaming subsystem. The
CDC execution model (a long-lived streaming loop) and config shape (nested
source / snowflake / streaming / dynamic_table blocks) differ enough from the
batch PipelineSpec that they get their own registry rather than being forced
into one schema. The runner (pipelines/cdc/run_cdc.py) and the SPCS service both
read specs through this module.

Scope: mysql_binlog is the only VERIFIED / supported source. postgres_wal,
sqlserver_cdc, and generic_incremental exist as reference adapters but are
rejected here until verified (see pipelines/cdc/references/sources.md).

Secrets: string values of the form ${ENV_VAR} are expanded from the process
environment at load time, so credentials (source password, Snowflake key) come
from the shell locally and from mounted SPCS secrets in-cluster — never inline
in the committed YAML.
"""

from __future__ import annotations

import copy
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from pipelines.cdc.errors import CDCConfigError

# Snowpipe Streaming reserves the '-streaming' suffix for the auto-created default
# pipe, so an explicitly-named pipe must not end in it (case-insensitive).
_RESERVED_PIPE_SUFFIX = "-streaming"

# Resolved relative to this file so the loader works from any working directory.
REGISTRY_PATH: Path = Path(__file__).parent / "config" / "registry.yml"

_ENV_REF = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")


def _expand_env(obj: Any) -> Any:
    """Recursively replace ${VAR} in string values from os.environ.

    Unresolved references are left literal so structural validation still works
    offline (e.g. in unit tests); the adapter/writer surfaces a clear connection
    error at runtime if a required secret was never provided.
    """
    if isinstance(obj, dict):
        return {k: _expand_env(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_expand_env(v) for v in obj]
    if isinstance(obj, str):
        return _ENV_REF.sub(lambda m: os.environ.get(m.group(1), m.group(0)), obj)
    return obj


@dataclass
class CDCSpec:
    """Fully-resolved, validated configuration for a single CDC pipeline."""

    name: str
    source: dict[str, Any]
    snowflake: dict[str, Any]
    streaming: dict[str, Any] = field(default_factory=dict)
    dynamic_table: dict[str, Any] = field(default_factory=dict)

    # --- convenience accessors -------------------------------------------------
    @property
    def source_type(self) -> str:
        return str(self.source.get("type", ""))

    @property
    def pipe(self) -> str:
        return str(self.snowflake.get("pipe", ""))

    @property
    def primary_key(self) -> list[str]:
        pk = self.source.get("primary_key")
        if pk is None:
            return []
        return [pk] if isinstance(pk, str) else list(pk)

    def validate(self) -> None:
        if not self.name:
            raise CDCConfigError("a CDC pipeline entry is missing `name`")

        if not isinstance(self.source, dict) or not self.source:
            raise CDCConfigError(f"CDC pipeline '{self.name}': `source` must be a non-empty mapping")

        # Source-type support (verified vs reference vs unknown) and source-specific
        # required keys are owned by the per-source packages under cdc/sources/.
        # Imported here (not at module top) to keep this module import-light.
        from pipelines.cdc import sources  # noqa: PLC0415

        sources.ensure_supported(self.source_type, self.name)
        sources.validate_source(self)

        if not isinstance(self.snowflake, dict) or not self.snowflake:
            raise CDCConfigError(f"CDC pipeline '{self.name}': `snowflake` must be a non-empty mapping")

        for key in (
            "account", "user", "role", "database", "schema",
            "landing_table", "pipe", "current_table",
        ):
            if not self.snowflake.get(key):
                raise CDCConfigError(f"CDC pipeline '{self.name}': snowflake.{key} is required")

        if self.pipe.lower().endswith(_RESERVED_PIPE_SUFFIX):
            raise CDCConfigError(
                f"CDC pipeline '{self.name}': snowflake.pipe '{self.pipe}' must not end in the "
                f"reserved '{_RESERVED_PIPE_SUFFIX}' suffix — use e.g. <TABLE>_CDC_PIPE"
            )

        # A private key is needed for Snowpipe Streaming; accept a file path or an
        # env var name that holds the PEM body (SPCS secret mount). One is required.
        if not (self.snowflake.get("private_key_path") or self.snowflake.get("private_key_env")):
            raise CDCConfigError(
                f"CDC pipeline '{self.name}': set snowflake.private_key_path (local file) "
                f"or snowflake.private_key_env (env var holding the PEM body, for SPCS)"
            )


@dataclass
class CDCRegistry:
    """In-memory view of the entire CDC pipeline registry."""

    pipelines: list[CDCSpec] = field(default_factory=list)

    def get(self, name: str) -> CDCSpec:
        for p in self.pipelines:
            if p.name == name:
                return p
        raise CDCConfigError(f"no CDC pipeline named '{name}' in the registry")


def load_cdc_registry(path: Path | str = REGISTRY_PATH) -> CDCRegistry:
    """Parse cdc/config/registry.yml, merge `defaults` into each pipeline, expand env, validate."""
    path = Path(path)
    if not path.exists():
        raise CDCConfigError(f"CDC registry file not found: {path}")

    raw: dict[str, Any] = yaml.safe_load(path.read_text()) or {}
    defaults: dict[str, Any] = raw.get("defaults") or {}
    entries: list[dict[str, Any]] = raw.get("pipelines") or []

    if not entries:
        raise CDCConfigError("cdc/config/registry.yml has no `pipelines` entries")

    specs: list[CDCSpec] = []
    seen: set[str] = set()

    for entry in entries:
        # Deep-merge defaults under each entry's blocks (entry wins per top-level key).
        merged: dict[str, Any] = copy.deepcopy(defaults)
        for k, v in entry.items():
            if isinstance(v, dict) and isinstance(merged.get(k), dict):
                merged[k] = {**merged[k], **v}
            else:
                merged[k] = v

        merged = _expand_env(merged)

        spec = CDCSpec(
            name=merged.get("name") or "",
            source=merged.get("source") or {},
            snowflake=merged.get("snowflake") or {},
            streaming=merged.get("streaming") or {},
            dynamic_table=merged.get("dynamic_table") or {},
        )
        spec.validate()

        if spec.name in seen:
            raise CDCConfigError(f"duplicate CDC pipeline name '{spec.name}'")
        seen.add(spec.name)
        specs.append(spec)

    return CDCRegistry(pipelines=specs)
