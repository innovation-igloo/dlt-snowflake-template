import DataTable from '../../components/DataTable';
import CodeBlock from '../../components/CodeBlock';
import Note from '../../components/Note';

const PY_COLLECTOR = `<span class="cmt"># in the runner, after each pipeline.run() — keyed off the registry name</span>
info = pipeline.<b>run</b>(source)
info.<b>raise_on_failed_jobs</b>()
counts = pipeline.last_trace.last_normalize_info.row_counts

<span class="cmt"># one row per (pipeline, load) in a shared control table: the collector</span>
ops = dlt.<b>pipeline</b>(pipeline_name=<span class="str">"ops_meta"</span>, destination=<span class="str">"snowflake"</span>, dataset_name=<span class="str">"OPS"</span>)
ops.<b>run</b>(
    [{<span class="str">"pipeline"</span>: spec.name, <span class="str">"load_id"</span>: info.loads_ids[0],
      <span class="str">"status"</span>: <span class="str">"ok"</span>, <span class="str">"row_counts"</span>: dict(counts),
      <span class="str">"finished_at"</span>: datetime.<b>utcnow</b>().<b>isoformat</b>()}],
    table_name=<span class="str">"_dlt_runs"</span>, write_disposition=<span class="str">"append"</span>,
)`;

const SQL_FLEET = `<span class="cmt">-- fleet-wide load health across ALL pipelines, one query</span>
<span class="kw">select</span> pipeline,
       <span class="kw">count</span>(*)                              <span class="kw">as</span> runs,
       <span class="kw">sum</span>(<span class="kw">iff</span>(status = <span class="str">'ok'</span>, 0, 1))         <span class="kw">as</span> failures,
       <span class="kw">max</span>(finished_at)                       <span class="kw">as</span> last_run
<span class="cmt">-- The collector writes to the OPS schema of whichever database the pipeline</span>
<span class="cmt">-- loads into, so this table is per target database, not central.</span>
<span class="kw">from</span> dlt_prod_db.ops._dlt_runs
<span class="kw">group by</span> pipeline
<span class="kw">order by</span> failures <span class="kw">desc</span>, last_run <span class="kw">desc</span>;`;

const PY_LOGTAG = `<span class="kw">import</span> logging
<span class="kw">from</span> snowflake.telemetry.logs <span class="kw">import</span> SnowflakeLogFormatter

base = logging.<b>getLogger</b>(<span class="str">"dlt_pipeline"</span>)
handler = logging.<b>StreamHandler</b>()
handler.<b>setFormatter</b>(SnowflakeLogFormatter())
base.<b>addHandler</b>(handler)

<span class="cmt"># tag every line with the pipeline name so the event table is groupable</span>
log = logging.<b>LoggerAdapter</b>(base, {<span class="str">"pipeline"</span>: spec.name})
log.<b>info</b>(<span class="str">"load complete"</span>, extra={<span class="str">"rows"</span>: counts})`;

const SQL_LOGTAG = `<span class="cmt">-- Fleet errors grouped by pipeline, via the ops layer.</span>
<span class="cmt">-- Read V_LOG_LINES, not the raw event table: SP_OBS_REFRESH has already parsed</span>
<span class="cmt">-- severity and pipeline out of the line, whichever log shape produced it.</span>
<span class="kw">select</span> pipeline,
       <span class="kw">count</span>(*) <span class="kw">as</span> errors
<span class="kw">from</span> dlt_db.ops.v_log_lines
<span class="kw">where</span> severity = <span class="str">'ERROR'</span>
  <span class="kw">and</span> event_ts > <span class="kw">dateadd</span>(<span class="str">'day'</span>, -1, <span class="kw">current_timestamp</span>())
<span class="kw">group by</span> pipeline
<span class="kw">order by</span> errors <span class="kw">desc</span>;`;

export default function MultiPipelineTab() {
  return (
    <>
      <p>
        With the registry, N pipelines run from one image on a shared pool and warehouse. Observability
        has to span all of them <b>automatically</b> — adding a pipeline to a registry file{' '}
        should not require touching a dashboard. Some of that is free; some needs a deliberate pattern.
      </p>

      <h3>What you get per pipeline for free</h3>
      <p>
        Because the runner does <code>dlt.pipeline(pipeline_name=spec.name, dataset_name=...)</code> for
        each entry, dlt writes its bookkeeping tables per pipeline with zero extra code:
      </p>
      <DataTable
        headers={['Signal', 'Where', 'Multi-pipeline behavior']}
        rows={[
          [
            <code>_dlt_loads</code>,
            "each pipeline's dataset",
            'One load-history table per dataset — isolated, but fragmented across datasets',
          ],
          [
            <code>_dlt_pipeline_state</code>,
            "each pipeline's dataset",
            <>
              Carries a <code>pipeline_name</code> column; incremental state is isolated per pipeline
            </>,
          ],
          [
            'container logs',
            'event table',
            <>
              Each job logs under its own <code>snow.service.name</code> (<code>dlt_job_&lt;name&gt;</code>)
            </>,
          ],
        ]}
      />

      <Note variant="warn">
        <b>The fragmentation trap.</b> Per-pipeline <code>_dlt_loads</code> means load history is split
        across N datasets, and event-table queries pinned to a single fixed{' '}
        <code>snow.service.name</code> see nothing at all, because job services here are unnamed and every
        run is a different <code>JOB_&lt;uuid&gt;</code>. Neither gives you a fleet view, and neither picks
        up a newly added pipeline on its own.
      </Note>

      <h3>Pattern 1: one control table (the collector)</h3>
      <p>
        Have the runner append every run to a single shared table keyed by pipeline. This is the actual
        &quot;collector&quot;, and it is dynamic by construction: the runner writes it for whatever
        pipeline it is handed, so new registry entries appear with no dashboard changes.
      </p>
      <CodeBlock label="runner: persist each run to OPS._dlt_runs" html={PY_COLLECTOR} />
      <CodeBlock label="fleet-wide health in one query" html={SQL_FLEET} />

      <h3>Pattern 2: tag logs with the pipeline</h3>
      <p>
        Attach <code>SnowflakeLogFormatter</code> and wrap the logger in a{' '}
        <code>LoggerAdapter</code> that injects <code>pipeline=spec.name</code>. Every line then carries the
        pipeline, so grouping by it spans the whole fleet instead of one job. This is what makes the
        pipeline identifiable at all, given that the service name is a per-run uuid.
      </p>
      <CodeBlock label="runner: pipeline-tagged structured logs" html={PY_LOGTAG} />
      <CodeBlock label="fleet errors grouped by pipeline (ops layer)" html={SQL_LOGTAG} />

      <Note variant="tip">
        <b>Read the ops layer, not the raw records.</b> The image installs{' '}
        <code>snowflake-telemetry-python</code> (the <code>telemetry</code> extra), so container
        logs really are structured and <code>RECORD:severity_text</code> plus{' '}
        <code>RECORD_ATTRIBUTES:pipeline</code> are populated. Two reasons to still go through{' '}
        <code>V_LOG_LINES</code>. First, only lines from the runner's own logger are structured:
        dlt's library logs are its own format, so a raw-record query silently misses most of your
        log volume. Second, <code>SP_OBS_REFRESH</code> resolves severity and pipeline for every
        shape and records which one it found in <code>LOG_FORMAT</code>, so one query covers all of
        them.
      </Note>

      <Note variant="warn">
        <b>Why structured logging is worth the dependency.</b> SPCS makes one event-table row per
        line of container stdout, so a plain-text traceback lands as N rows and only the first has a
        parseable severity prefix. Measured on this template before the extra was added, 236 of 499
        log lines were unclassifiable <code>continuation</code> rows.{' '}
        <code>SnowflakeLogFormatter</code> serialises one logging call to one line, putting the whole
        traceback in <code>exception.stacktrace</code>: a verified failing run now produces a single
        row with <code>severity_text = ERROR</code>, <code>exception.type</code>, the pipeline name,
        and a 575-character trace that would otherwise have been 9 rows. One limit, measured rather
        than assumed: SPCS caps a log record at <b>16 KiB</b> and splits anything larger into
        consecutive rows of at most 16,384 bytes, losing nothing (a 100,000-byte line became six
        full rows plus a 1,696-byte remainder). For structured logs that split cuts the JSON
        mid-string, so the line stops parsing and falls back to unstructured: the bytes survive but{' '}
        <code>severity_text</code>, <code>attributes.pipeline</code> and{' '}
        <code>exception.stacktrace</code> do not. Reaching it needs a very large exception message,
        which appears twice per record; traceback depth is not the risk, since Python collapses
        repeated frames.
      </Note>

      <Note variant="tip">
        <b>Keep it dynamic.</b> Both patterns key off the registry <code>name</code>: a control table
        written per run and logs tagged with the pipeline. Once wired, adding a pipeline to{' '}
        a registry file needs <b>zero</b> observability changes — it just shows up in the
        fleet queries. Optionally register a <code>TRACKING_MODULES</code> hook so the export fires
        uniformly regardless of which pipeline ran.
      </Note>
    </>
  );
}
