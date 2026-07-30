"""CDC capture adapter base + the change-record contract.

An adapter turns a source's changes into the standard change-record contract:
    { <business cols...>, "_cdc_op":"I|U|D", "_deleted":bool,
      "_cdc_seq":<int>, "_cdc_read_at":"YYYY-MM-DD HH:MM:SS" (UTC) }

Contract (all methods): open(), reset(), poll()->list[dict], checkpoint(), close().
poll() is non-blocking: return whatever changes are currently available (possibly []),
advancing the in-memory position. The orchestrator calls checkpoint() after a successful
append so restarts resume exactly.

Each source is its own package under pipelines/cdc/sources/<source>/ (adapter.py +
config.py + README.md). Dispatch lives in pipelines/cdc/sources/__init__.py.
"""
from __future__ import annotations

from datetime import datetime, timezone


def utc_now_str() -> str:
    return datetime.now(timezone.utc).replace(tzinfo=None).isoformat(sep=" ")


class CDCAdapter:
    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.source = cfg["source"]

    def reset(self) -> None:
        """Set capture position to the source's current head and persist it."""
        raise NotImplementedError

    def open(self) -> None:
        """Connect; restore position from checkpoint (or head if none)."""
        raise NotImplementedError

    def poll(self) -> list[dict]:
        """Return new contract records since last poll (non-blocking; may be empty)."""
        raise NotImplementedError

    def checkpoint(self) -> None:
        """Persist the current source position for exact resume."""
        raise NotImplementedError

    def close(self) -> None:
        pass
