import CodeBlock from '../components/CodeBlock';
import DataTable from '../components/DataTable';
import Note from '../components/Note';

const THREE = `<span class="cmt"># laptop -&gt; DuckDB. No credentials, no Snowflake.</span>
make run-local     NAME=sample

<span class="cmt"># laptop -&gt; Snowflake, using your snow connection and your own dev schema.</span>
make run-snowflake NAME=sample

<span class="cmt"># a Snowflake container -&gt; Snowflake. Secret and EAI come from the registry.</span>
make run-spcs      NAME=sample`;

const SELECT = `<span class="cmt"># a subset of a pipeline's resources (space-separated, quoted)</span>
make run-local NAME=pg_public RESOURCE=<span class="str">"customers orders"</span>

<span class="cmt"># every pipeline in a group</span>
make run-local GROUP=batch_hourly

<span class="cmt"># override a query parameter for a backfill. my_api here is a rest_api pipeline</span>
<span class="cmt"># you add: query params apply to an API source, not to the two shipped pipelines.</span>
make run-local NAME=my_api PARAM=<span class="str">"state=open"</span>

<span class="cmt"># name the resource when a pipeline has more than one</span>
make run-local NAME=my_api RESOURCE=orders PARAM=<span class="str">"orders:since=2026-01-01"</span>`;

const PARENT = `<span class="cmt"># WRONG: line_items is the child. By the time it runs, each request is</span>
<span class="cmt"># already about one order — and the parent has listed EVERY order.</span>
make run-local NAME=my_api PARAM=<span class="str">"line_items:since=2026-01-01"</span>

<span class="cmt"># RIGHT: filter the resource that lists the parents.</span>
make run-local NAME=my_api PARAM=<span class="str">"orders:since=2026-01-01"</span>`;

const TOKENS = `resources:
  - name: forecasts
    endpoint:
      params:
        <span class="cmt"># resolved at run time, because a Task passes no arguments</span>
        date: <span class="str">"{yesterday}"</span>`;

const PREFLIGHT = `<span class="cmt"># Missing credentials are collected and reported TOGETHER, before any request.</span>
$ make run-local NAME=weather_example
RuntimeError: pipeline 'weather_example' is missing 2 secret(s):
  sources.weather.api_key      (env: SOURCES__WEATHER__API_KEY)
  sources.weather.account_id   (env: SOURCES__WEATHER__ACCOUNT_ID)

<span class="cmt"># A merge disposition with no key is refused rather than silently appending.</span>
$ make run-local NAME=my_api
RuntimeError: resource 'orders' uses write_disposition=merge but declares no
primary_key or merge_key. Every run would append duplicates.`;

export default function Running() {
  return (
    <section className="page">
      <div className="wrap">
        <p className="kicker">Ops</p>
        <h2>Running and selecting</h2>
        <p className="sub">
          Three run targets, named for where the work happens and where the data lands, plus the
          flags that let you load less than everything.
        </p>

        <CodeBlock label="the three run targets" html={THREE} />

        <DataTable
          headers={['Target', 'Runs on', 'Writes to', 'Credentials']}
          rows={[
            [
              <code>run-local</code>,
              'your laptop',
              'a local DuckDB file',
              <>
                none for <code>sample</code>
              </>,
            ],
            [
              <code>run-snowflake</code>,
              'your laptop',
              <>
                <code>DLT_DEV_DB.DEV_&lt;user&gt;</code>
              </>,
              <>
                your <code>snow</code> connection
              </>,
            ],
            [
              <code>run-spcs</code>,
              'a Snowflake container',
              <>
                <code>DLT_DEV_DB.DEV_&lt;user&gt;</code>
              </>,
              <>
                a Snowflake <code>SECRET</code>
              </>,
            ],
          ]}
        />

        <Note variant="tip">
          <b>These were renamed.</b> <code>run</code> became <code>run-local</code>,{' '}
          <code>run-sf</code> became <code>run-snowflake</code>, and <code>dev-run</code> became{' '}
          <code>run-spcs</code>. The old names encoded <i>how</i>; the new ones encode where the work
          runs and where the data lands, which is the part people actually get wrong.
        </Note>

        <p>
          All three take the same selection flags, and <code>run-local</code> is the right place to
          try a change: identical command shape, no credentials, nothing written to Snowflake.
        </p>

        <h3>Selecting less than everything</h3>
        <CodeBlock label="terminal" html={SELECT} />

        <DataTable
          headers={['Flag', 'Selects', 'Notes']}
          rows={[
            [
              <code>NAME=</code>,
              'one pipeline',
              <>
                required unless <code>GROUP=</code> is set
              </>,
            ],
            [
              <code>GROUP=</code>,
              'every pipeline in a group',
              <>
                <code>run-local</code> and <code>run-snowflake</code> only
              </>,
            ],
            [<code>RESOURCE=</code>, "a subset of that pipeline's resources", 'space-separated, quoted'],
            [
              <code>PARAM=</code>,
              'query-parameter overrides',
              <>
                <code>k=v</code>, or <code>resource:k=v</code>
              </>,
            ],
          ]}
        />

        <h3>A filter belongs on the parent</h3>
        <p>
          For a pipeline that lists items and then fetches one request per item, the prefix is not
          optional. Put the filter on the child and nothing happens — except that the parent lists
          everything the source holds, turning a few hundred requests into several thousand while
          still loading the wrong scope.
        </p>
        <CodeBlock label="terminal" html={PARENT} />

        <h3>Runtime tokens</h3>
        <p>
          A Task passes <b>no arguments</b>, so anything a scheduled run needs at 09:00 has to live
          in the registry. A token is how a moving date window gets there without going stale.
        </p>
        <CodeBlock label="registries/*.yml" html={TOKENS} />

        <DataTable
          headers={['Token', 'Resolves to']}
          rows={[
            [<code>{'{today}'}</code>, <>
              <code>YYYY-MM-DD</code>, today, UTC
            </>],
            [<code>{'{yesterday}'}</code>, <>
              <code>YYYY-MM-DD</code>, yesterday, UTC
            </>],
            [<code>{'{current_year}'}</code>, <code>YYYY</code>],
            [<code>{'{current_month}'}</code>, <code>MM</code>],
          ]}
        />

        <Note>
          <b>Only an exact match is substituted</b>, so <code>since_{'{today}'}</code> is left
          alone. A <code>--param</code> override still wins, because it merges <i>after</i> the token
          resolves — so scheduling changes nothing about how you load history. The resolved values
          are logged (<code>resolved runtime tokens</code>) because a wrong one is otherwise
          invisible: the run succeeds, the row counts look ordinary, and only querying the data would
          show it.
        </Note>

        <Note variant="tip">
          <b>Prefer dlt's own incremental loading where the source has a usable cursor.</b> A
          rest_api entry can reference <code>{'{incremental.start_value}'}</code>, which dlt
          resolves from the last loaded cursor value (an <code>updated_at</code>, say) rather than
          from the token table above. Tokens are for sources with no cursor to track.
        </Note>

        <h3>Preflight checks</h3>
        <p>
          Two classes of failure are caught before a single request goes out, because both are much
          cheaper to see at the start than to diagnose afterwards.
        </p>
        <CodeBlock label="terminal" html={PREFLIGHT} />

        <Note>
          <b>Missing secrets are collected, not reported one at a time.</b> Failing on the first
          one turns a three-credential source into three round trips through a container start.
        </Note>

        <Note variant="warn">
          <b>
            A <code>merge</code> disposition with no key is refused.
          </b>{' '}
          dlt would otherwise append, so the table grows on every run and looks fine until someone
          counts. The invariant worth checking after any load is that{' '}
          <code>COUNT(*)</code> equals the distinct count of the merge key.{' '}
          <code>scd2</code> is exempt, because accumulating history is the point.
        </Note>

        <h3>What ran, and with what</h3>
        <p>
          Every run appends one row to <code>OPS._DLT_RUNS</code> in the destination database, next
          to the data it describes. <code>resources</code> and <code>params</code> are{' '}
          <code>NULL</code> for a whole-pipeline run and populated for a filtered one, so a partial
          load cannot masquerade as a complete one afterwards.
        </p>
        <Note variant="tip">
          The three root runbooks — <code>MAKE-COMMANDS.md</code>,{' '}
          <code>MAKE-COMMANDS-SPCS.md</code> and <code>MAKE-COMMANDS-PROD.md</code> — cover the
          verification queries and a symptom/cause/fix table for each runner.
        </Note>
      </div>
    </section>
  );
}
