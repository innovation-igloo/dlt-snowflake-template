"""Source-agnostic Snowpipe Streaming writer (High-Performance Architecture).

Receives change-record dicts (the standard CDC contract) from ANY adapter and streams
them to a Snowflake landing table via a named HPA pipe. Flush cadence is tunable and
bounds latency. Offset tokens are epoch-based so they stay monotonic across restarts
(exactly-once) without persisting an offset file.

This module is identical for every source — only the capture adapter differs.
"""
from __future__ import annotations

import json
import os
import time
from typing import Iterable


class StreamingWriter:
    def __init__(self, sf: dict, streaming: dict):
        self.sf = sf
        self.channel_name = streaming.get("channel", "cdc_ch")
        self.flush_interval = float(streaming.get("flush_interval_s", 1.0))
        self.client = None
        self.channel = None
        self._base = int(time.time() * 1_000_000)  # monotonic offset base across restarts
        self._n = 0
        self._pending_read_at: list = []
        self._last_flush = time.time()
        self.latencies: list[float] = []  # capture->commit seconds (best-effort)

    def open(self) -> None:
        from snowflake.ingest.streaming import StreamingIngestClient  # noqa: PLC0415
        account = self.sf["account"]
        key = self._load_private_key()
        profile = {
            "account": account,
            "user": self.sf["user"],
            "url": self.sf.get("url", f"https://{account}.snowflakecomputing.com:443"),
            "private_key": key,
            "role": self.sf["role"],
        }
        pf = f"/tmp/ss_profile_{self.sf['user']}.json"
        with open(pf, "w") as f:
            json.dump(profile, f)
        self.client = StreamingIngestClient(
            client_name=self.sf.get("client_name", "dlt_cdc"),
            db_name=self.sf["database"], schema_name=self.sf["schema"],
            pipe_name=self.sf["pipe"], profile_json=pf,
        )
        self.channel, _ = self.client.open_channel(channel_name=self.channel_name)

    def _load_private_key(self) -> str:
        """Return the RSA private key PEM body.

        Precedence: an env var named by snowflake.private_key_env (the SPCS secret
        mount pattern — the mounted secret's value IS the PEM body), else the file
        at snowflake.private_key_path (local runs). Snowpipe Streaming requires
        key-pair auth, so exactly one must be provided.
        """
        env_name = self.sf.get("private_key_env")
        if env_name and os.environ.get(env_name):
            return os.environ[env_name]
        path = self.sf.get("private_key_path")
        if path:
            return open(os.path.expanduser(path)).read()
        raise ValueError(
            "no private key: set snowflake.private_key_env (env var holding the PEM "
            "body, for SPCS) or snowflake.private_key_path (local file)"
        )

    def append(self, records: Iterable[dict]) -> int:
        n = 0
        for rec in records:
            self._n += 1
            self.channel.append_row(rec, offset_token=str(self._base + self._n))
            self._pending_read_at.append(rec.get("_cdc_read_at"))
            n += 1
        return n

    def maybe_flush(self, force: bool = False) -> None:
        if not self._pending_read_at:
            return
        if not force and time.time() - self._last_flush < self.flush_interval:
            return
        self.channel.wait_for_flush(timeout_seconds=30)
        fw = time.time()
        # best-effort capture->commit latency using the contract's _cdc_read_at (UTC epoch)
        for ra in self._pending_read_at:
            ts = _to_epoch(ra)
            if ts is not None:
                self.latencies.append(round(fw - ts, 3))
        self._pending_read_at.clear()
        self._last_flush = fw

    def summary(self) -> dict | None:
        if not self.latencies:
            return None
        s = sorted(self.latencies)
        n = len(s)
        def pct(p):
            return round(s[min(n - 1, int(p * n))], 2)
        return {"rows": n, "min": round(s[0], 2), "p50": pct(0.50), "p75": pct(0.75),
                "p95": pct(0.95), "max": round(s[-1], 2)}

    def close(self) -> None:
        try:
            if self.channel:
                self.channel.close()
        finally:
            if self.client:
                self.client.close()


def _to_epoch(v) -> float | None:
    """Parse an ISO 'YYYY-MM-DD HH:MM:SS[.ffffff]' (UTC) string to epoch seconds."""
    if not v:
        return None
    from datetime import datetime, timezone
    try:
        return datetime.fromisoformat(str(v)).replace(tzinfo=timezone.utc).timestamp()
    except ValueError:
        return None
