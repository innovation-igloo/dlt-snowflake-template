import RepoTree from '../components/RepoTree';
import Note from '../components/Note';

const TREE = `<span class="dir">dlt-snowflake-template/</span>
&#9500;&#9472; README.md                    <span class="cmt"># quickstart: clone &rarr; configure &rarr; first load</span>
&#9500;&#9472; MAKE-COMMANDS.md             <span class="cmt"># runbook: laptop (run-local, run-snowflake)</span>
&#9500;&#9472; MAKE-COMMANDS-SPCS.md        <span class="cmt"># runbook: container by hand (run-spcs)</span>
&#9500;&#9472; MAKE-COMMANDS-PROD.md        <span class="cmt"># runbook: scheduled Tasks</span>
&#9500;&#9472; Makefile                     <span class="cmt"># uv setup + setup-base/prod/dev + the three run-* targets</span>
&#9500;&#9472; pyproject.toml               <span class="cmt"># dlt[snowflake] + backends + dialect drivers + ruff/pytest</span>
&#9500;&#9472; uv.lock                      <span class="cmt"># pinned deps (uv sync)</span>
&#9500;&#9472; .gitignore                   <span class="cmt"># MUST ignore .dlt/secrets.toml</span>
&#9500;&#9472; <span class="dir">.dlt/</span>
&#9474;   &#9500;&#9472; config.toml              <span class="cmt"># non-secret: backend, staging, normalization, retries</span>
&#9474;   &#9492;&#9472; secrets.toml.example     <span class="cmt"># every auth method, documented, no real secrets</span>
&#9500;&#9472; <span class="dir">pipelines/</span>
&#9474;   &#9500;&#9472; run.py                   <span class="cmt"># THE entry point: dispatches on a pipeline's source type</span>
&#9474;   &#9500;&#9472; registry_sync.py         <span class="cmt"># push every registries/*.yml -&gt; OPS.PIPELINE_REGISTRY</span>
&#9474;   &#9500;&#9472; <span class="dir">common/</span>                 <span class="cmt"># shared by every runner package</span>
&#9474;   &#9474;   &#9500;&#9472; models.py            <span class="cmt"># PipelineSpec + validation; imports with NO runtime deps</span>
&#9474;   &#9474;   &#9500;&#9472; runner.py            <span class="cmt"># secrets, tokens, params, preflight, execution, CLI</span>
&#9474;   &#9474;   &#9500;&#9472; registry_store.py    <span class="cmt"># runtime read of OPS.PIPELINE_REGISTRY (SPCS OAuth / env)</span>
&#9474;   &#9474;   &#9500;&#9472; observability.py     <span class="cmt"># tagged logs + OPS._DLT_RUNS collector</span>
&#9474;   &#9474;   &#9492;&#9472; snowflake_session.py <span class="cmt"># connector session (PAT / key-pair / OAuth token)</span>
&#9474;   &#9500;&#9472; <span class="dir">api_batch/</span>              <span class="cmt"># claims: rest_api, sample</span>
&#9474;   &#9474;   &#9500;&#9472; run.py               <span class="cmt"># SUPPORTED_SOURCES + build_source, nothing else</span>
&#9474;   &#9474;   &#9500;&#9472; config_transforms.py <span class="cmt"># rest_api config shape: constants, --param merge</span>
&#9474;   &#9474;   &#9500;&#9472; sample_source.py     <span class="cmt"># in-code generator (zero-dep smoke: local + SPCS)</span>
&#9474;   &#9474;   &#9492;&#9472; <span class="dir">registries/</span>        <span class="cmt"># one YAML per source system (github, sample, ...)</span>
&#9474;   &#9500;&#9472; <span class="dir">db_batch/</span>               <span class="cmt"># claims: sql_database</span>
&#9474;   &#9474;   &#9500;&#9472; run.py
&#9474;   &#9474;   &#9492;&#9472; <span class="dir">registries/</span>        <span class="cmt"># one YAML per source database</span>
&#9474;   &#9492;&#9472; <span class="dir">cdc/</span>                    <span class="cmt"># Snowpipe Streaming subsystem (separate flow)</span>
&#9500;&#9472; <span class="dir">sql/</span>                        <span class="cmt"># Snowflake bootstrap DDL, grouped by scope (run base first)</span>
&#9474;   &#9500;&#9472; <span class="dir">base/</span>                   <span class="cmt"># shared control plane (run once)</span>
&#9474;   &#9474;   &#9500;&#9472; 01_roles.sql         <span class="cmt"># DLT_LOADER_ROLE + DLT_DEV_ROLE (USERADMIN)</span>
&#9474;   &#9474;   &#9500;&#9472; 02_control_plane.sql <span class="cmt"># DLT_DB: OPS + DEPLOY, image repo, grants (SYSADMIN)</span>
&#9474;   &#9474;   &#9492;&#9472; 03_registry.sql      <span class="cmt"># OPS.PIPELINE_REGISTRY + @DEPLOY.SPECS</span>
&#9474;   &#9500;&#9472; <span class="dir">prod/</span>                   <span class="cmt"># production data + compute</span>
&#9474;   &#9474;   &#9500;&#9472; 01_prod_db.sql       <span class="cmt"># DLT_PROD_DB (RAW + OPS)</span>
&#9474;   &#9474;   &#9500;&#9472; 02_compute.sql       <span class="cmt"># DLT_POOL + DLT_WH (GENERATION = '2')</span>
&#9474;   &#9474;   &#9500;&#9472; 03_service_user.sql  <span class="cmt"># DLT_LOADER + RSA key-pair</span>
&#9474;   &#9474;   &#9492;&#9472; 03b_service_user_oidc.sql <span class="cmt"># keyless CI/CD user (GitHub OIDC) [optional]</span>
&#9474;   &#9500;&#9472; <span class="dir">dev/</span>                    <span class="cmt"># isolated in-Snowflake development</span>
&#9474;   &#9474;   &#9500;&#9472; 01_dev_db.sql        <span class="cmt"># DLT_DEV_DB + CREATE SCHEMA (per-dev DEV_&lt;user&gt;)</span>
&#9474;   &#9474;   &#9492;&#9472; 02_compute.sql       <span class="cmt"># DLT_DEV_POOL + DLT_DEV_WH (GENERATION = '2')</span>
&#9474;   &#9500;&#9472; <span class="dir">sources/</span>                <span class="cmt"># PER-SOURCE assets, one directory per source system</span>
&#9474;   &#9474;   &#9492;&#9472; <span class="dir">github/</span>             <span class="cmt"># 02_external_access.sql + 03_secrets.sql</span>
&#9474;   &#9492;&#9472; <span class="dir">cdc/</span>                    <span class="cmt"># streaming checkpoints, secrets, object templates</span>
&#9500;&#9472; <span class="dir">deploy/</span>
&#9474;   &#9500;&#9472; snow_env.py              <span class="cmt"># reuse a snow CLI connection as env vars</span>
&#9474;   &#9500;&#9472; <span class="dir">spcs/</span>
&#9474;   &#9474;   &#9500;&#9472; Dockerfile           <span class="cmt"># one image runs any pipeline; registry NOT baked in</span>
&#9474;   &#9474;   &#9500;&#9472; dlt_job.tmpl.yaml    <span class="cmt"># prod spec, rendered LOCALLY and inlined into each Task</span>
&#9474;   &#9474;   &#9500;&#9472; dlt_dev_job.tmpl.yaml <span class="cmt"># dev spec: binds a SECRET, writes DLT_DEV_DB.DEV_&lt;user&gt;</span>
&#9474;   &#9474;   &#9500;&#9472; dlt_dev_job_nosecret.tmpl.yaml <span class="cmt"># dev spec for no-secret sources (e.g. sample)</span>
&#9474;   &#9474;   &#9492;&#9472; cdc_service.tmpl.yaml <span class="cmt"># long-running CDC service spec (streaming subsystem)</span>
&#9474;   &#9492;&#9472; <span class="dir">tasks/</span>
&#9474;       &#9492;&#9472; generate_tasks.py    <span class="cmt"># one CREATE OR ALTER TASK per scheduled pipeline</span>
&#9500;&#9472; <span class="dir">tools/</span>
&#9474;   &#9500;&#9472; new_source.py            <span class="cmt"># make new-source: scaffolds DDL + a registry entry</span>
&#9474;   &#9492;&#9472; build_plan.py            <span class="cmt"># make plan: renders a markdown plan to standalone HTML</span>
&#9500;&#9472; <span class="dir">tests/</span>                      <span class="cmt"># all offline; no Snowflake, no network</span>
&#9500;&#9472; <span class="dir">.github/workflows/</span>
&#9474;   &#9500;&#9472; ci.yml                   <span class="cmt"># lint + import checks + tests + Task/resume parity</span>
&#9474;   &#9492;&#9472; deploy.yml               <span class="cmt"># OIDC CD: sync registries, apply + resume Tasks</span>
&#9492;&#9472; <span class="dir">docs/</span>
    &#9492;&#9472; <span class="dir">development-gameplan/</span>    <span class="cmt"># this docs site (React)</span>`;

export default function RepoStructure() {
  return (
    <section className="page">
      <div className="wrap">
        <p className="kicker">Scaffold</p>
        <h2>Repository structure</h2>
        <p className="sub">
          A predictable layout so a new user knows exactly where config, pipelines, Snowflake DDL, and
          deployment artifacts live.
        </p>

        <RepoTree html={TREE} />

        <Note>
          <b>One package per flow, and they never import each other.</b> A runner package owns
          exactly two things — the source types it claims (<code>SUPPORTED_SOURCES</code>) and a{' '}
          <code>build_source</code> that turns a registry entry into a dlt source. Everything that
          does not differ by source type lives in <code>pipelines/common/</code>.{' '}
          <code>pipelines/run.py</code> is the only entry point: it asks each package what it
          claims, then dispatches. That is why a Task, the Makefile and the SPCS image all need
          nothing but a pipeline <i>name</i>.
        </Note>

        <Note variant="tip">
          <b>
            <code>pipelines/common/models.py</code> imports with no runtime dependencies
          </b>{' '}
          — not dlt, not the Snowflake connector. CI proves it in a subprocess with both blocked,
          because <code>generate_tasks.py</code> imports it to emit Task DDL on a deploy runner
          where neither is installed.
        </Note>

        <Note>
          <b>
            Dependencies (<code>pyproject.toml</code>):
          </b>{' '}
          <code>dlt[snowflake]</code>, plus <code>connectorx</code> and <code>pyarrow</code> for fast SQL
          extraction, plus the source dialect drivers you need: <code>psycopg2-binary</code> (Postgres),{' '}
          <code>pyodbc</code> (SQL Server), <code>pymysql</code> (MySQL/MariaDB), <code>oracledb</code>{' '}
          (Oracle). REST needs no extra driver.
        </Note>
      </div>
    </section>
  );
}
