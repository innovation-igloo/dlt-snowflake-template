"""CDC orchestrator: capture adapter -> Snowpipe Streaming writer, continuous loop.

Registry-driven peer to pipelines/run.py. Selects a CDC pipeline by name from
pipelines/cdc/config/registry.yml (loaded + validated by cdc_config), opens one capture
stream + one long-lived Snowpipe Streaming channel, and streams changes until the
duration elapses (0 = forever), checkpointing the source position for exact resume.

Usage:
    python -m pipelines.cdc.run_cdc --list
    python -m pipelines.cdc.run_cdc <name> --reset          # set position to source head, exit
    python -m pipelines.cdc.run_cdc <name> --duration 0     # stream continuously
    python -m pipelines.cdc.run_cdc <name> --flush-interval 1.0

--reset            set capture position to the source head (skip history), then exit
--duration N       run for N seconds (0 = run forever); default 60
--flush-interval   override streaming.flush_interval_s for this run
"""
from __future__ import annotations

import argparse
import sys
import time

from pipelines.cdc.cdc_config import CDCSpec, load_cdc_registry
from pipelines.cdc.sources import get_adapter
from pipelines.cdc.streaming_writer import StreamingWriter
from pipelines.common.observability import configure_logging


def _spec_to_cfg(spec: CDCSpec) -> dict:
    """Assemble the adapter/writer cfg dict from a validated CDCSpec."""
    return {
        "pipeline_name": spec.name,
        "source": spec.source,
        "snowflake": spec.snowflake,
        "streaming": spec.streaming,
        "dynamic_table": spec.dynamic_table,
    }


def run_cdc(spec: CDCSpec, *, reset: bool, duration: int) -> int:
    """Run one CDC pipeline: reset-and-exit, or stream for `duration` seconds."""
    log = configure_logging(spec.name)
    cfg = _spec_to_cfg(spec)
    adapter = get_adapter(cfg)

    if reset:
        adapter.reset()
        log.info("reset capture position to source head; run again without --reset to stream")
        return 0

    writer = StreamingWriter(spec.snowflake, spec.streaming)
    adapter.open()
    writer.open()

    forever = duration == 0
    log.info(
        "streaming (source=%s table=%s -> %s.%s.%s, flush=%.1fs, duration=%s)",
        spec.source_type, spec.source.get("table"),
        spec.snowflake.get("database"), spec.snowflake.get("schema"),
        spec.snowflake.get("landing_table"), writer.flush_interval,
        "forever" if forever else duration,
    )

    t0 = time.time()
    total = 0
    try:
        while forever or time.time() - t0 < duration:
            recs = adapter.poll()
            if recs:
                total += writer.append(recs)
                writer.maybe_flush()
                adapter.checkpoint()
            else:
                writer.maybe_flush()
                time.sleep(0.2)
    except KeyboardInterrupt:
        log.info("interrupted; flushing final batch")
    finally:
        writer.maybe_flush(force=True)
        adapter.checkpoint()
        adapter.close()
        writer.close()
        summ = writer.summary()
        if summ:
            log.info("capture->commit latency (s): %s", summ)
        log.info("streamed %d change rows over %.0fs", total, time.time() - t0)
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(
        prog="pipelines.cdc.run_cdc",
        description="Run a Snowpipe Streaming CDC pipeline registered in cdc/config/registry.yml.",
    )
    p.add_argument("name", nargs="?", help="name of the CDC pipeline to run")
    p.add_argument("--list", action="store_true", help="print the CDC registry and exit")
    p.add_argument("--reset", action="store_true",
                   help="set capture position to the source head, then exit")
    p.add_argument("--duration", type=int, default=60, help="seconds to stream; 0 = forever")
    p.add_argument("--flush-interval", type=float, default=None,
                   help="override streaming.flush_interval_s")
    a = p.parse_args(sys.argv[1:] if argv is None else argv)

    registry = load_cdc_registry()

    if a.list:
        for s in registry.pipelines:
            print(
                f"{s.name:<24} source={s.source_type:<14} "
                f"table={str(s.source.get('table')):<16} pipe={s.pipe}"
            )
        return 0

    if not a.name:
        p.error("a pipeline name is required (or use --list)")

    spec = registry.get(a.name)
    if a.flush_interval is not None:
        spec.streaming = {**spec.streaming, "flush_interval_s": a.flush_interval}

    return run_cdc(spec, reset=a.reset, duration=a.duration)


if __name__ == "__main__":
    raise SystemExit(main())
