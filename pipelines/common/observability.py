"""Structured logging and run-metadata collection for the dlt pipeline runner.

Two public entry points:

    configure_logging(pipeline_name) -> logging.LoggerAdapter
        Attaches a structured formatter to the "dlt_pipeline" logger (once)
        and returns an adapter that injects {"pipeline": pipeline_name} into
        every log record.

    record_run(spec, *, status, load_id, row_counts, error) -> None
        Best-effort: writes one row to <destination database>.OPS._DLT_RUNS via a
        transient dlt pipeline.  Any exception is swallowed so the data load is
        never blocked by telemetry failures.

WHERE THE RUN TABLE LIVES, AND WHY IT IS FRAGMENTED
    _DLT_RUNS is written to the DESTINATION database, not to the control plane.
    A pipeline whose registry entry sets `database: SALES` writes to
    SALES_PROD_DB.OPS._DLT_RUNS, so there is one run table per target database
    rather than one for the fleet.

    That is deliberate: run metadata lives beside the data it describes, so a
    consumer granted one database sees its own run history and nothing else.
    The cost is that anything wanting a fleet-wide view has to union across
    databases, which is exactly what SP_OBS_REFRESH (sql/ops/05_refresh.sql)
    does, looping target databases from the registry.
"""

from __future__ import annotations

import logging
import os
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from pipelines.common.models import PipelineSpec

_LOG_CONFIGURED: bool = False


class _PipelineDefaultFilter(logging.Filter):
    """Ensure every record has a `pipeline` attribute.

    The handler's formatter references %(pipeline)s, but records emitted without
    a LoggerAdapter (module-level `log`, and record_run's warnings) don't set it.
    Without this, formatting raises KeyError('pipeline') and floods stderr.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        if not hasattr(record, "pipeline"):
            record.pipeline = "-"
        return True


def configure_logging(pipeline_name: str) -> logging.LoggerAdapter:
    """Attach a structured handler to the 'dlt_pipeline' logger (idempotent).

    Uses SnowflakeLogFormatter if snowflake.telemetry can be imported, otherwise a plain
    Formatter that writes the pipeline name into the message text.

    THE IMPORT IS THE SWITCH, AND THAT IS DELIBERATE. The package ships in the
    `telemetry` extra, which deploy/spcs/Dockerfile installs and a local `uv sync` does
    not. So containers emit JSON that SPCS parses into RECORD and RECORD_ATTRIBUTES,
    while `make run-local` stays readable. No environment sniffing, and nothing to keep
    in sync. Installing the extra locally does switch local output to JSON, which is the
    one surprising consequence.

    WHY STRUCTURED IS WORTH IT. SPCS splits container stdout on newlines and makes one
    event-table row per line, so a plain-text traceback arrives as N rows of which only
    the first carries a parseable severity prefix. Measured on a real run before this
    extra existed: 236 of 499 log lines were unclassifiable continuation rows.
    SnowflakeLogFormatter serialises one logging call to one line, putting the whole
    traceback in attributes as exception.stacktrace, so the same failure is one row with
    severity_text ERROR.

    Either shape works downstream. SP_OBS_REFRESH (sql/ops/05) branches on the shape it
    finds and records it in LOG_LINES.LOG_FORMAT, so V_LOG_LINES.SEVERITY and .PIPELINE
    are populated either way.

    THE 16 KiB RECORD LIMIT, MEASURED RATHER THAN ASSUMED. Snowflake documents a 16 KiB
    maximum record size for SPCS container logs but not what happens above it. Probed
    directly, emitting single lines from 1 KB to 100 KB: an oversized line is SPLIT into
    consecutive rows of at most 16,384 bytes, and nothing is lost. A 100,000-byte line
    became six 16,384-byte rows plus a 1,696-byte remainder. It is not dropped, and it is
    not reduced to TIMESTAMP/RECORD_TYPE/RESOURCE_ATTRIBUTES: that is a different,
    documented behaviour belonging to the separate 1 MB payload limit.

    The consequence for structured logs is the part that bites. Splitting cuts the JSON
    mid-string, so the first chunk no longer parses and SPCS falls back to unstructured
    for the whole line. Measured: at 16,000 bytes RECORD:severity_text was present; at
    16,500 it was null and the raw JSON text sat in VALUE instead. So an oversized record
    keeps its bytes but loses severity_text, attributes.pipeline, exception.type and
    exception.stacktrace, degrading into exactly the multi-row shape that
    LOG_FORMAT calls 'continuation'.

    Reaching that needs a very large exception MESSAGE, which appears twice per record
    (exception.message and again inside exception.stacktrace). Traceback depth is not the
    risk: Python collapses repeated frames, and a 500-deep recursion measured 4.9 KB.

    Level is read from the LOG_LEVEL env var (default: INFO).
    """
    global _LOG_CONFIGURED

    base = logging.getLogger("dlt_pipeline")

    if not _LOG_CONFIGURED:
        _LOG_CONFIGURED = True

        level_name: str = os.environ.get("LOG_LEVEL", "INFO").upper()
        level: int = getattr(logging, level_name, logging.INFO)
        base.setLevel(level)

        handler = logging.StreamHandler()
        handler.setLevel(level)
        handler.addFilter(_PipelineDefaultFilter())

        try:
            from snowflake.telemetry.logs import SnowflakeLogFormatter  # type: ignore[import]  # noqa: PLC0415 -- the `telemetry` extra; absent locally on purpose

            formatter: logging.Formatter = SnowflakeLogFormatter()
        except Exception:  # noqa: BLE001 -- extra not installed, use the readable local formatter
            formatter = logging.Formatter(
                "%(asctime)s %(levelname)s %(name)s [pipeline=%(pipeline)s] %(message)s"
            )

        handler.setFormatter(formatter)
        base.addHandler(handler)

    return logging.LoggerAdapter(base, {"pipeline": pipeline_name})


# Explicit column hints for _DLT_RUNS. Inference gets two of these wrong, and both
# failures are silent.
#
#   row_counts  is a dict keyed by TABLE NAME. Left to inference, dlt normalizes it into
#               a child table with one column per table name, which grows without bound
#               as pipelines are added. Typed `json` it lands as a single VARIANT.
#
#   error       and the other nullable columns matter for a subtler reason: A COLUMN THAT
#               RECEIVES NO DATA DURING A LOAD IS NOT CREATED AT ALL. So `error`, the
#               column you query to find failures, does not exist until the first failure
#               creates it. Every dashboard built on a healthy account then breaks the
#               moment it is pointed at a fresh one, and the query that would tell you
#               what went wrong is the one that errors.
#
# Declaring a column here puts it in the dlt schema, which is what makes it exist in the
# destination on the FIRST load even when its value is NULL. That is the whole point of
# listing columns that carry no type ambiguity: `load_id` and `service_name` are plain
# text and would infer fine, but only if a row ever supplied them.
_RUN_COLUMNS: dict[str, Any] = {
    "row_counts": {"data_type": "json"},
    "error": {"data_type": "text"},
    "load_id": {"data_type": "text"},
    "resources": {"data_type": "text"},
    "params": {"data_type": "json"},
    "service_name": {"data_type": "text"},
}


def record_run(
    spec: PipelineSpec,
    *,
    status: str,
    load_id: str | None,
    row_counts: dict[str, Any] | None,
    error: str | None = None,
    resources: list[str] | None = None,
    params: dict[str, Any] | None = None,
) -> None:
    """Append one run-metadata row to <destination database>.OPS._DLT_RUNS.

    *resources* and *params* record how the run was narrowed. A partial run that reports
    itself as a whole-pipeline run makes the run history lie, which is worse than not
    recording it at all.

    This function is *best-effort*: any exception is caught and logged as a
    warning so a telemetry failure never blocks the actual data load. Telemetry that can
    break a data load is worse than no telemetry.
    """
    _log = logging.getLogger("dlt_pipeline")

    try:
        import dlt  # noqa: PLC0415 — deferred to avoid hard dep at module load

        destination: str = os.environ.get("DLT_DESTINATION") or spec.destination

        ops_pipeline = dlt.pipeline(
            pipeline_name="ops_meta",
            destination=destination,
            dataset_name="OPS",
        )

        record: dict[str, Any] = {
            "pipeline": spec.name,
            "load_id": load_id,
            "status": status,
            "row_counts": row_counts,
            "error": error,
            # Stored as a joined string rather than a list so it stays a flat column;
            # a list would normalize into a child table for a value that is only ever
            # read alongside its run.
            "resources": ",".join(resources) if resources else None,
            "params": params,
            # SPCS sets this in every container. It is what lets the observability layer
            # join a run row to its container telemetry by EQUALITY rather than by a
            # timestamp window, which is the weakest link in that join: _DLT_RUNS has no
            # query id, so without this two runs of the same pipeline finishing close
            # together can only be told apart by time.
            #
            # Values differ by how the job was submitted, and neither is a bug:
            #   prod  JOB_<uuid>        a Task submits an UNNAMED job service
            #   dev   dlt_dev_<name>    make run-spcs names it explicitly
            # Absent outside SPCS (local runs), hence the plain .get with no default.
            "service_name": os.environ.get("SNOWFLAKE_SERVICE_NAME"),
            "finished_at": datetime.now(timezone.utc).isoformat(),
        }

        ops_pipeline.run(
            [record],
            table_name="_dlt_runs",
            write_disposition="append",
            columns=_RUN_COLUMNS,
        )

    except Exception as exc:  # noqa: BLE001
        _log.warning(
            "record_run failed for pipeline '%s' (status=%s): %s",
            spec.name,
            status,
            exc,
        )
