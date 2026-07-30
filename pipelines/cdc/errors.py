"""Shared CDC exception type.

Lives in its own module so both the config loader (cdc_config) and the per-source
packages (cdc.sources.*) can raise/catch it without an import cycle.
"""

from __future__ import annotations


class CDCConfigError(ValueError):
    """Raised when a CDC registry entry is missing required fields or malformed."""
