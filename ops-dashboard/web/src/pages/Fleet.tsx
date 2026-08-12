import { useEffect, useState } from 'react'
import { fetchIncidentCounts, fetchOverview, fetchTargets } from '../api/client.ts'
import type { AnomalyKind, OverviewPayload, TargetPanel, TargetSummary } from '../api/types.ts'
import { AnnotationNote } from '../components/AnnotationNote.tsx'
import type { FilterChip } from '../components/FilterChipRow.tsx'
import { FilterChipRow } from '../components/FilterChipRow.tsx'
import { Expander } from '../components/Expander.tsx'
import { HealthCard } from '../components/HealthCard.tsx'
import { HealthyAggregate } from '../components/HealthyAggregate.tsx'
import { Legend } from '../components/Legend.tsx'
import { EmptyState, QuietNote } from '../components/QuietNote.tsx'
import { SectionHead } from '../components/SectionHead.tsx'
import { StatTile } from '../components/StatTile.tsx'
import { TimelineBoard } from '../components/TimelineBoard.tsx'
import { TopBar } from '../components/TopBar.tsx'
import { ALL_TARGETS, useTargetFilter } from '../hooks/useTargetFilter.ts'
import { hhmm, longDay, num, weekday } from '../utils/format.ts'

const INCIDENT_DAYS = 7

const WORST_LABEL: Record<AnomalyKind, string> = {
  missing: 'WORST: RECORD MISSING',
  missed: 'WORST: MISSED SLOT',
  failure: 'WORST: FAILING',
  disagree: 'WORST: DISAGREEMENT',
  ok: 'ALL SUCCEEDED',
}

// A disagreement earns a panel badge but not the red one: it is unresolved,
// not failed.
const WORST_BAD = new Set<AnomalyKind>(['missing', 'missed', 'failure'])

function isAbort(error: unknown): boolean {
  return error instanceof DOMException && error.name === 'AbortError'
}

function message(error: unknown): string {
  return error instanceof Error ? error.message : String(error)
}

interface PanelProps {
  panel: TargetPanel
  open: boolean
  onToggle: () => void
}

function TargetPanelSection({ panel, open, onToggle }: PanelProps) {
  const bad = WORST_BAD.has(panel.worst)

  return (
    <section className={panel.anomaly_count > 0 ? 'spanel attn' : 'spanel'}>
      {/* Clicking the row is a mouse convenience; the caret button is the
          accessible control, so it is the only nested interactive element. */}
      <div className="spanel-head" onClick={onToggle}>
        <span className="sname">{panel.target}</span>
        <span className="cells">
          <span>
            <b>{panel.pipelines}</b> pipelines
          </span>
          <span className={bad ? 'worst bad' : 'worst'}>{WORST_LABEL[panel.worst]}</span>
          <span>
            <b className={panel.missed_slots_today > 0 ? 'bad' : undefined}>
              {panel.missed_slots_today}
            </b>{' '}
            missed slot{panel.missed_slots_today === 1 ? '' : 's'}
          </span>
          <span>
            <b>{num(panel.rows_today)}</b> rows today
          </span>
        </span>
        <span className="toggle">
          <Expander
            open={open}
            onToggle={onToggle}
            label={`${open ? 'Collapse' : 'Expand'} the ${panel.target} panel`}
          />
        </span>
      </div>

      {open ? (
        <div className="spanel-body">
          {panel.anomaly_count > 0 ? (
            <div className="grid">
              {panel.cards.map((card) => (
                <HealthCard key={card.pipeline} target={panel.target} card={card} />
              ))}
              {panel.healthy_count > 0 ? <HealthyAggregate count={panel.healthy_count} /> : null}
            </div>
          ) : (
            <QuietNote>
              Nothing to render: all <b>{panel.pipelines}</b> pipelines are healthy today, 0
              anomalies. A healthy target database contributes exactly one header line to this page.
            </QuietNote>
          )}
        </div>
      ) : null}
    </section>
  )
}

export default function Fleet() {
  const { target, setTarget, search } = useTargetFilter()
  const [allTargets, setAllTargets] = useState<TargetSummary[]>([])
  const [overview, setOverview] = useState<OverviewPayload | null>(null)
  const [incidentCount, setIncidentCount] = useState<number | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [laneOverrides, setLaneOverrides] = useState<Record<string, boolean>>({})
  const [panelOverrides, setPanelOverrides] = useState<Record<string, boolean>>({})

  useEffect(() => {
    const control = new AbortController()
    fetchTargets(control.signal)
      .then((payload) => setAllTargets(payload.targets))
      .catch((cause: unknown) => {
        if (!isAbort(cause)) setError(message(cause))
      })
    return () => control.abort()
  }, [])

  useEffect(() => {
    const control = new AbortController()
    setError(null)
    setOverview(null)
    fetchOverview(target, control.signal)
      .then(setOverview)
      .catch((cause: unknown) => {
        if (!isAbort(cause)) setError(message(cause))
      })
    return () => control.abort()
  }, [target])

  useEffect(() => {
    const control = new AbortController()
    setIncidentCount(null)
    fetchIncidentCounts(target, INCIDENT_DAYS, control.signal)
      .then((payload) =>
        setIncidentCount(Object.values(payload.counts).reduce((total, n) => total + n, 0)),
      )
      // The strip must still render when only the incident count is unavailable.
      .catch(() => undefined)
    return () => control.abort()
  }, [target])

  if (error) {
    return (
      <>
        <TopBar />
        <main className="wrap">
          <EmptyState message="Could not load the fleet overview" detail={error} bad />
        </main>
      </>
    )
  }

  if (!overview) {
    return (
      <>
        <TopBar />
        <main className="wrap">
          <EmptyState message="Loading fleet overview" />
        </main>
      </>
    )
  }

  const { summary, board } = overview
  const anomalies = new Map(overview.targets.map((panel) => [panel.target, panel.anomaly_count]))
  const fleetPipelines = allTargets.reduce((total, entry) => total + entry.pipelines, 0)

  const chips: FilterChip[] = [
    {
      value: ALL_TARGETS,
      label: 'All',
      count: fleetPipelines || summary.pipelines,
      anomalies:
        target === ALL_TARGETS
          ? overview.targets.reduce((total, panel) => total + panel.anomaly_count, 0)
          : undefined,
    },
    ...allTargets.map((entry) => ({
      value: entry.target,
      label: entry.target,
      count: entry.pipelines,
      // Undefined rather than 0 when the current payload does not cover it.
      anomalies: anomalies.get(entry.target),
    })),
  ]

  const meta = `${weekday(overview.now)} ${overview.date} · ${summary.targets} targets · ${
    summary.pipelines
  } pipelines · DLT_DB.OPS · refreshed ${hhmm(overview.now)} UTC`

  return (
    <>
      <TopBar meta={meta} />
      <main className="wrap">
        <h1>Fleet overview</h1>
        <p className="subtitle">
          The target database is the unit of layout, mirroring the backend: one row per run in
          PIPELINE_RUNS tagged with TARGET_DATABASE, so one panel and one board lane per target.
          Detail appears only where something is wrong.
        </p>

        <div className="summary">
          <StatTile value={summary.pipelines} label={`Pipelines · ${summary.targets} targets`} />
          <StatTile value={summary.slots_today} label="Cron slots today" />
          <StatTile value={summary.succeeded_today} label="Succeeded" />
          <StatTile value={summary.failed_today} label="Failed" alert={summary.failed_today > 0} />
          <StatTile
            value={summary.missing_today}
            label="Record missing"
            alert={summary.missing_today > 0}
          />
          <StatTile
            value={summary.missed_today}
            label="Expected, no run"
            alert={summary.missed_today > 0}
          />
          <StatTile value={summary.upcoming_today} label="Upcoming" />
          <StatTile
            value={incidentCount ?? '.'}
            label={`Incidents · ${INCIDENT_DAYS} days`}
            to={{ pathname: '/incidents', search }}
          />
        </div>

        <FilterChipRow chips={chips} value={target} onChange={setTarget} />

        <AnnotationNote label="Annotation, global filter:">
          This one chip row scopes every page, including the incident feed, because "target" is just
          a predicate on PIPELINE_RUNS.TARGET_DATABASE. It lives in the URL as ?target=, so a
          filtered view is shareable and survives a reload.
        </AnnotationNote>

        <SectionHead
          title="Today's schedule board"
          count={`${hhmm(board.window.start)} to ${hhmm(board.window.end)} UTC · ${longDay(
            overview.date,
          )} · one lane per target, expand for pipelines`}
        />

        <Legend />

        <TimelineBoard
          window={board.window}
          now={overview.now}
          targets={board.targets}
          isExpanded={(name) => laneOverrides[name] ?? (anomalies.get(name) ?? 0) > 0}
          onToggle={(name) =>
            setLaneOverrides((current) => ({
              ...current,
              [name]: !(current[name] ?? (anomalies.get(name) ?? 0) > 0),
            }))
          }
        />

        <AnnotationNote label="Annotation, exaggerated widths:">
          A block's left edge is its real start time against the axis, but its width is duration at
          roughly 20x scale: real runs are 50 to 130 seconds and would be under two pixels on a true
          day-wide axis. Two stagger rows dodge overlaps in the rolled-up target lanes. The hatched
          DLT_RECORD_MISSING block and the dashed "expected but no run row" slot render at the
          target level too, so absence stays loud even when every lane is collapsed.
        </AnnotationNote>

        <SectionHead
          title="Target panels"
          count="one rollup line per target · cards render only for pipelines needing a human"
        />

        {overview.targets.map((panel) => (
          <TargetPanelSection
            key={panel.target}
            panel={panel}
            open={panelOverrides[panel.target] ?? panel.anomaly_count > 0}
            onToggle={() =>
              setPanelOverrides((current) => ({
                ...current,
                [panel.target]: !(current[panel.target] ?? panel.anomaly_count > 0),
              }))
            }
          />
        ))}

        <AnnotationNote label="Annotation, management by exception:">
          Healthy pipelines never render a card, so the card count is the triage queue length rather
          than the fleet size. When every target database is healthy this page is a few one-line
          headers tall, whatever the target count. Adding a target adds lines, not screens.
        </AnnotationNote>
      </main>
    </>
  )
}
