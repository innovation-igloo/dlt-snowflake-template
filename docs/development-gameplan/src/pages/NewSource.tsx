import CodeBlock from '../components/CodeBlock';
import DataTable from '../components/DataTable';
import Flow from '../components/Flow';
import Note from '../components/Note';
import RepoTree from '../components/RepoTree';

const SCAFFOLD = `<span class="cmt"># one command per new source system</span>
make new-source NAME=weather HOST=api.weather.example

<span class="cmt"># then review, edit the placeholders, and apply the DDL</span>
make setup-source SOURCE=weather CONFIRM=1
make sync-apply                       <span class="cmt"># push the new registry entry to the table</span>
make run-local NAME=weather_example   <span class="cmt"># prove it before it touches Snowflake</span>`;

const GENERATED = `<span class="dir">sql/sources/weather/</span>
&#9500;&#9472; 01_databases.sql         <span class="cmt"># WEATHER_DEV_DB + WEATHER_PROD_DB, and the grants</span>
&#9500;&#9472; 02_external_access.sql   <span class="cmt"># NETWORK RULE + EAI for api.weather.example (ACCOUNTADMIN)</span>
&#9492;&#9472; 03_secrets.sql           <span class="cmt"># CREATE SECRET, value left UNSET on purpose</span>
<span class="dir">pipelines/api_batch/registries/</span>
&#9492;&#9472; weather-registry.yml     <span class="cmt"># one pipeline entry, pre-wired to all three</span>`;

const REGISTRY = `defaults:
  destination: snowflake
  database: WEATHER          <span class="cmt"># the STEM -&gt; WEATHER_DEV_DB / WEATHER_PROD_DB</span>
  dataset_name: RAW
  <span class="cmt"># These three names must match sql/sources/weather/ exactly.</span>
  secret: WEATHER_DB.OPS.WEATHER_API_KEY
  env_var: SOURCES__WEATHER__API_KEY
  external_access: WEATHER_API_EAI

pipelines:
  - name: weather_example
    source: rest_api
    config:
      client:
        base_url: <span class="str">"https://api.weather.example/v1/"</span>
        auth:
          type: api_key
          <span class="cmt"># The secret: prefix marks a reference, not a literal.</span>
          <span class="cmt"># sources.weather.api_key -&gt; SOURCES__WEATHER__API_KEY</span>
          api_key: <span class="str">"secret:sources.weather.api_key"</span>
      resources:
        - name: forecasts`;

const SECRET_SQL = `<span class="kw">USE ROLE</span> SYSADMIN;

<span class="cmt">-- Created WITHOUT a value on purpose: a real key must never be committed.</span>
<span class="kw">CREATE SECRET IF NOT EXISTS</span> WEATHER_DB.OPS.WEATHER_API_KEY
  TYPE = GENERIC_STRING
  SECRET_STRING = <span class="str">'REPLACE_ME'</span>
  COMMENT = <span class="str">'Weather API key for the weather_example pipeline'</span>;

<span class="cmt">-- Mounting a secret needs READ, not USAGE. This is the most common miss.</span>
<span class="kw">GRANT READ ON SECRET</span> WEATHER_DB.OPS.WEATHER_API_KEY <span class="kw">TO ROLE</span> DLT_LOADER_ROLE;
<span class="kw">GRANT READ ON SECRET</span> WEATHER_DB.OPS.WEATHER_API_KEY <span class="kw">TO ROLE</span> DLT_DEV_ROLE;`;

export default function NewSource() {
  return (
    <section className="page">
      <div className="wrap">
        <p className="kicker">Scaffold</p>
        <h2>Adding a source</h2>
        <p className="sub">
          A new source system needs four artifacts that have to agree with each other by name. The
          scaffolder writes all four together so they cannot disagree on the first attempt.
        </p>

        <Flow
          nodes={[
            { icon: '🧩', title: 'make new-source', sub: 'writes 4 files', variant: 'src' },
            { icon: '✏️', title: 'edit', sub: 'endpoints + placeholders' },
            { icon: '🔐', title: 'make setup-source', sub: 'applies the DDL' },
            { icon: '📥', title: 'make sync-apply', sub: 'registry → table', variant: 'dest' },
          ]}
        />

        <CodeBlock label="terminal" html={SCAFFOLD} />

        <h3>What it generates</h3>
        <RepoTree html={GENERATED} />

        <h3>The five names that have to match</h3>
        <p>
          This is the whole point of scaffolding it rather than writing it by hand. Four files
          reference each other by name, and a mismatch does not fail at deploy time — it fails
          inside a container at 09:00 UTC, usually as a <code>KeyError</code> that names none of
          them.
        </p>

        <DataTable
          headers={['Name', 'Declared in', 'Consumed by']}
          rows={[
            [
              <code>WEATHER</code>,
              <>
                registry <code>database:</code> stem
              </>,
              <>
                resolved to <code>WEATHER_DEV_DB</code> / <code>WEATHER_PROD_DB</code>, created by{' '}
                <code>01_databases.sql</code>
              </>,
            ],
            [
              <code>WEATHER_API_EAI</code>,
              <>
                <code>02_external_access.sql</code>
              </>,
              <>
                registry <code>external_access:</code>, emitted into the Task DDL
              </>,
            ],
            [
              <code>WEATHER_DB.OPS.WEATHER_API_KEY</code>,
              <>
                <code>03_secrets.sql</code>
              </>,
              <>
                registry <code>secret:</code>, mounted by the job spec
              </>,
            ],
            [
              <code>SOURCES__WEATHER__API_KEY</code>,
              <>
                registry <code>env_var:</code>
              </>,
              <>the env var the container binds that secret to</>,
            ],
            [
              <code>sources.weather.api_key</code>,
              <>
                registry <code>config</code>, with the <code>secret:</code> prefix
              </>,
              <>
                what dlt actually reads — must be the <code>env_var</code> lowercased with{' '}
                <code>__</code> as dots
              </>,
            ],
          ]}
        />

        <Note variant="warn">
          <b>
            <code>env_var</code> is not free-form.
          </b>{' '}
          It is the dlt config path uppercased with dots replaced by double underscores.{' '}
          <code>sources.weather.api_key</code> becomes <code>SOURCES__WEATHER__API_KEY</code>. Get
          it wrong and nothing fails at submission — the container starts, runs, and dies inside dlt
          with a <code>KeyError</code>.
        </Note>

        <CodeBlock label="pipelines/api_batch/registries/weather-registry.yml" html={REGISTRY} />

        <h3>The secret is created empty</h3>
        <CodeBlock label="sql/sources/weather/03_secrets.sql" html={SECRET_SQL} />

        <Note variant="warn">
          <b>Set the real value by hand, and never commit it.</b> The scaffolder writes{' '}
          <code>REPLACE_ME</code> deliberately so a placeholder can never be mistaken for a working
          credential. Update it with <code>ALTER SECRET ... SET SECRET_STRING = '...'</code> from a
          session you trust.
        </Note>

        <Note variant="tip">
          <b>
            Mounting a secret needs <code>READ</code>, not <code>USAGE</code>.
          </b>{' '}
          A missing <code>READ</code> surfaces as{' '}
          <code>SECRET ... does not exist or not authorized</code> — one message for two very
          different problems. Check <code>SHOW GRANTS ON SECRET &lt;name&gt;</code> before hunting
          for a typo in the object name.
        </Note>

        <h3>Two things the scaffolder does not do</h3>
        <p>
          <b>It only scaffolds REST sources.</b> A relational source needs{' '}
          <code>01_databases.sql</code> and nothing else — no EAI, no secret object if the
          credential lives in <code>.dlt/secrets.toml</code> — so it is a hand-edit against the
          existing <code>db_batch</code> registry rather than a generated triplet.
        </p>
        <p>
          <b>It does not always write three SQL files.</b> A source that reuses the shared{' '}
          <code>DLT</code> database stem needs no <code>01_databases.sql</code>; the shipped{' '}
          <code>sql/sources/github/</code> has only the external-access and secret files for exactly
          that reason. Per-source databases are a choice, not a requirement.
        </p>

        <Note>
          <b>
            <code>make setup-source</code> spans two admin roles.
          </b>{' '}
          <code>02_external_access.sql</code> needs <code>ACCOUNTADMIN</code>; the other two need{' '}
          <code>SYSADMIN</code>. Each file selects its own role with <code>USE ROLE</code>, so the
          target runs them under your connection's default and they self-correct — but only if you
          actually hold both roles.
        </Note>
      </div>
    </section>
  );
}
