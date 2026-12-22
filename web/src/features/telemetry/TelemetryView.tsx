/**
 * Telemetry & Health (ARCHITECTURE.md §10.9): the newest run, how often prices are checked, one panel per
 * source, the searches and the freshness of the newest run, coverage, the latency trend and the runs.
 */
import { ChevronRight } from 'lucide-react'
import { type ReactNode, useId, useState } from 'react'
import type {
  Freshness,
  GlobalStats,
  HealthStatus,
  LookupStats,
  OutcomeCounts,
  ProviderHealth,
  RunRecord,
  SlotInfo,
  SummaryBundle,
  TelemetryDoc,
} from '../../types/bundles'
import { LoadError, Loading } from '../../components/DataState'
import { HealthBadge, ProviderStatusBadge, StaleTag } from '../../components/ui'
import { NO_DATA_COLOR, WARMING_COLOR } from '../../lib/colors'
import type { DataError } from '../../lib/data'
import {
  NOT_AVAILABLE,
  formatHours,
  formatInt,
  formatLatency,
  formatMinutes,
  formatPct,
  formatRelative,
  formatUtc,
  plural,
} from '../../lib/format'
import { useNow } from '../../lib/hooks'
import { isStale, nextScrape, nextScrapeSentence, parseCron, scrapeMinutes, staleTitle } from '../../lib/schedule'
import {
  HEALTH_COLOR,
  OUTCOME_LABELS,
  PROVIDER_SENTENCE,
  cx,
  providerName,
  stopReasonText,
  whatToExpect,
} from '../../lib/status'
import { LatencyChart } from './LatencyChart'

/** Relative times ("2h 14m ago") count from a clock that ticks every 30 seconds. */
const CLOCK_MS = 30_000

const LIVE_COLOR = '#4ADE80'
const PRICED_COLOR = '#E2E8F0'
const GATEWAY_COLOR = '#94A3B8'

const HEALTH_STATUSES: readonly HealthStatus[] = ['HEALTHY', 'DEGRADED', 'ERROR']
const OUTCOMES = Object.keys(OUTCOME_LABELS) as Array<keyof OutcomeCounts>

/** Seconds with one decimal unless whole: 289 gives '289 s', 276.8 gives '276.8 s'. */
function formatSeconds(seconds: number): string {
  return `${Number.isInteger(seconds) ? seconds : seconds.toFixed(1)} s`
}

function Panel({ title, aside, children, className }: { title: string; aside?: ReactNode; children: ReactNode; className?: string }) {
  const id = useId()
  return (
    <section aria-labelledby={id} className={cx('min-w-0 rounded-md border border-line bg-panel', className)}>
      <header className="flex flex-wrap items-baseline justify-between gap-2 border-b border-line px-4 py-2.5">
        <h2 id={id} className="text-xs font-bold text-ink">
          {title}
        </h2>
        {aside !== undefined && <div className="text-2xs text-ink-3">{aside}</div>}
      </header>
      <div className="p-4">{children}</div>
    </section>
  )
}

function Stat({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="min-w-0">
      <dt className="text-2xs text-ink-3">{label}</dt>
      <dd className="num text-[0.9375rem] text-ink">{children}</dd>
    </div>
  )
}

function Num({ children }: { children: ReactNode }) {
  return <span className="num text-ink">{children}</span>
}

// ---------------------------------------------------------------- 1. overview

function Overview({ telemetry }: { telemetry: TelemetryDoc }) {
  const nowMs = useNow(CLOCK_MS)
  const id = useId()
  const { health, current, schedule } = telemetry
  const color = HEALTH_COLOR[health.status]
  return (
    <section aria-labelledby={id} className="space-y-2 rounded-md border bg-panel px-4 py-3.5" style={{ borderColor: `${color}55` }}>
      <h2 id={id} className="sr-only">
        Overview
      </h2>
      <div className="flex flex-wrap items-center gap-2">
        <HealthBadge status={health.status} size="md" />
        {isStale(schedule, telemetry.mode, nowMs) && <StaleTag cadenceHours={schedule.cadence_hours} />}
      </div>
      {health.reasons.length > 0 && (
        <ul className="list-inside list-disc text-xs text-ink-2">
          {health.reasons.map((r) => (
            <li key={r}>{r}</li>
          ))}
        </ul>
      )}
      <p className="text-xs text-ink-2">
        {`Newest run: started ${formatUtc(current.started_at)} (${formatRelative(current.started_at, nowMs)}), took ${formatSeconds(current.duration_s)}, mode ${current.mode}`}
      </p>
    </section>
  )
}

// ---------------------------------------------------------------- 2. how often prices are checked

function SchedulePanel({ telemetry, summary }: { telemetry: TelemetryDoc; summary: SummaryBundle }) {
  const nowMs = useNow(CLOCK_MS)
  const { schedule, mode } = telemetry
  const slot = parseCron(schedule.cron)
  const next = nextScrapeSentence(nextScrape(schedule, mode, nowMs))
  return (
    <Panel title="How often prices are checked">
      <div className="space-y-2 text-xs leading-relaxed text-ink-2">
        <p>
          SkyWatch looks for new prices about every {plural(schedule.cadence_hours, 'hour')}.{' '}
          {slot !== null && slot.everyHours === 1 ? (
            `GitHub starts the scrape workflow at minute ${slot.minute} of every hour, but it starts only one to five of these 24 hourly runs a day, so the time between scrapes varies.`
          ) : (
            <>
              GitHub starts the scrape workflow on the schedule <span className="num text-ink">{schedule.cron}</span> (UTC), but it does
              not start every scheduled run, so the time between scrapes varies.
            </>
          )}{' '}
          A scheduled run scrapes only when the newest scrape that counts started at least{' '}
          {formatMinutes(scrapeMinutes(schedule.cadence_hours, schedule.tolerance_minutes))} ago. Otherwise it ends within seconds and
          changes nothing. A run you start by hand always scrapes.
        </p>
        <p>
          A scrape counts when its searches were answered, when the source stopped it, or when searching was switched off. A run
          that got no answer at all does not count, so the next hourly run tries again.
        </p>
        {next !== null && <p className="text-ink">{next}</p>}
        {isStale(schedule, mode, nowMs) && <p className="text-caution">{staleTitle(schedule.cadence_hours)}</p>}
        <h3 className="pt-2 text-xs font-bold text-ink">What to expect</h3>
        <ul className="list-disc space-y-1 pl-5">
          {whatToExpect(summary.stats.trips_total, summary.settings, telemetry.lookups).map(({ lead, text }) => (
            <li key={lead}>
              <strong className="font-bold text-ink">{lead}.</strong> {text}
            </li>
          ))}
        </ul>
      </div>
    </Panel>
  )
}

// ---------------------------------------------------------------- 3. sources

function ProviderPanel({ name, provider }: { name: string; provider: ProviderHealth }) {
  const nowMs = useNow(CLOCK_MS)
  const { requests: r, latency_ms: l } = provider
  return (
    <Panel title={providerName(name)}>
      <div className="space-y-1">
        <ProviderStatusBadge status={provider.status} />
        <p className="text-xs text-ink-2">{PROVIDER_SENTENCE[provider.status]}</p>
      </div>
      <ul className="mt-3 space-y-1 border-t border-line pt-3 text-xs text-ink-2">
        <li>
          Last answer{' '}
          {provider.last_ok_at ? (
            <span className="num text-ink" title={formatUtc(provider.last_ok_at)}>
              {formatRelative(provider.last_ok_at, nowMs)}
            </span>
          ) : (
            <Num>never</Num>
          )}
        </li>
        <li>
          Last error: <span className="num break-words text-ink">{provider.last_error ?? 'none'}</span>
        </li>
        <li>
          Requests: <Num>{`${formatInt(r.total)} (${formatInt(r.ok)} OK, ${plural(r.errors, 'error')}, ${formatInt(r.http_429)} HTTP 429)`}</Num>
        </li>
        <li>
          Latency{' '}
          <Num>{l.n > 0 ? `p50 ${formatLatency(l.p50)} · p95 ${formatLatency(l.p95)} · max ${formatLatency(l.max)}` : NOT_AVAILABLE}</Num>
        </li>
      </ul>
    </Panel>
  )
}

// ---------------------------------------------------------------- 4. searches

function SearchesPanel({ lookups: l }: { lookups: LookupStats }) {
  const answered = l.found + l.empty
  return (
    <Panel title="Searches in the newest run">
      <dl className="grid grid-cols-3 gap-x-4 gap-y-3 sm:grid-cols-5">
        {OUTCOMES.map((k) => (
          <Stat key={k} label={OUTCOME_LABELS[k]}>
            {formatInt(l[k])}
          </Stat>
        ))}
      </dl>
      <ul className="mt-4 space-y-1 text-xs text-ink-2">
        <li>
          Trips checked <Num>{formatInt(l.trips_checked)}</Num>, with a price <Num>{formatInt(l.trips_priced)}</Num>
        </li>
        <li>
          Extra searches <Num>{formatInt(l.follow_ups)}</Num>
        </li>
        <li>
          Median answer time <Num>{answered > 0 ? formatLatency(l.median_answer_ms) : NOT_AVAILABLE}</Num>
        </li>
        <li>
          Stopped: <span className="text-ink">{stopReasonText(l.stop_reason)}</span>
        </li>
        <li>
          Time used <Num>{formatSeconds(l.loop_seconds)}</Num>
        </li>
      </ul>
    </Panel>
  )
}

// ---------------------------------------------------------------- 5. freshness

type SlotCount = 'trips_total' | 'trips_with_price' | 'checked_7d' | 'never_checked' | 'last_try_failed'

/** The count columns of the table per slot, between the slot and "Median age". */
const SLOT_COUNTS: ReadonlyArray<readonly [SlotCount, string]> = [
  ['trips_total', 'Trips'],
  ['trips_with_price', 'With a price'],
  ['checked_7d', 'Checked in 7 days'],
  ['never_checked', 'Never checked'],
  ['last_try_failed', 'Last check failed'],
]

/** The slots of by_slot: the active slots in calendar order, then any other slot id in key order. */
function slotRows(freshness: Freshness, slots: readonly SlotInfo[]): Array<{ id: string; label: string }> {
  const known = slots.filter((s) => Object.hasOwn(freshness.by_slot, s.id)).map((s) => ({ id: s.id, label: s.label }))
  const other = Object.keys(freshness.by_slot)
    .filter((id) => !slots.some((s) => s.id === id))
    .sort()
    .map((id) => ({ id, label: id }))
  return [...known, ...other]
}

function FreshnessPanel({ freshness, slots }: { freshness: Freshness | null; slots: readonly SlotInfo[] }) {
  if (freshness === null) {
    return (
      <Panel title="Freshness">
        <p className="text-xs text-ink-2">Freshness is not known yet. It appears after the first scrape that saves its prices.</p>
      </Panel>
    )
  }
  const f = freshness
  return (
    <Panel title="Freshness" aside="as of the newest run that saved its prices">
      <ul className="space-y-1 text-xs text-ink-2">
        <li>
          Trips with a price <Num>{formatInt(f.trips_with_price)}</Num> of <Num>{formatInt(f.trips_total)}</Num>
        </li>
        <li>
          Checked in the last 24 hours / 3 days / 7 days{' '}
          <span className="num whitespace-nowrap text-ink">
            {formatInt(f.checked_1d)} / {formatInt(f.checked_3d)} / {formatInt(f.checked_7d)}
          </span>
        </li>
        <li>
          Never checked <Num>{formatInt(f.never_checked)}</Num>
        </li>
        <li>
          Last check failed <Num>{formatInt(f.last_try_failed)}</Num>
        </li>
        <li>
          Median age of prices <Num>{formatHours(f.median_age_hours)}</Num>
        </li>
      </ul>
      <div className="mt-4 overflow-x-auto">
        <table className="w-full min-w-[40rem] border-collapse text-xs">
          <caption className="sr-only">Freshness per trip slot</caption>
          <thead className="text-2xs text-ink-3">
            <tr className="border-b border-line">
              <th scope="col" className="py-1.5 pr-3 text-left font-normal">
                Slot
              </th>
              {[...SLOT_COUNTS.map(([, label]) => label), 'Median age'].map((h) => (
                <th key={h} scope="col" className="px-2 py-1.5 text-right font-normal">
                  {h}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {slotRows(f, slots).map(({ id, label }) => {
              const c = f.by_slot[id]
              return (
                <tr key={id} className="border-b border-line/60">
                  <th scope="row" className="py-1.5 pr-3 text-left font-normal text-ink">
                    {label}
                  </th>
                  {SLOT_COUNTS.map(([key]) => (
                    <td key={key} className="num px-2 py-1.5 text-right text-ink-2">
                      {formatInt(c[key])}
                    </td>
                  ))}
                  <td className="num px-2 py-1.5 text-right whitespace-nowrap text-ink-2">{formatHours(c.median_age_hours)}</td>
                </tr>
              )
            })}
          </tbody>
        </table>
      </div>
    </Panel>
  )
}

// ---------------------------------------------------------------- 6. coverage

interface Share {
  label: string
  value: number
  color: string
}

function ShareRows({ title, total, rows }: { title: string; total: number; rows: readonly Share[] }) {
  return (
    <div>
      <h3 className="mb-2 text-2xs text-ink-3">
        {title} (of <span className="num text-ink-2">{formatInt(total)}</span>)
      </h3>
      <ul className="space-y-2.5">
        {rows.map((r) => (
          <li key={r.label} data-testid="coverage-row" className="grid grid-cols-[minmax(0,15rem)_minmax(3rem,1fr)_3rem] items-center gap-3 text-xs">
            <span className="flex min-w-0 items-center gap-2">
              <span aria-hidden className="size-2 shrink-0 rounded-sm" style={{ background: r.color }} />
              <span className="truncate text-ink" title={r.label}>
                {r.label}
              </span>
            </span>
            <span aria-hidden className="h-1.5 rounded-full bg-line">
              <span className="block h-full rounded-full" style={{ width: `${(r.value / Math.max(total, 1)) * 100}%`, background: r.color }} />
            </span>
            <span className="num text-right text-ink">{formatInt(r.value)}</span>
          </li>
        ))}
      </ul>
    </div>
  )
}

/** The counts of the summary, like those of the strip: a run that failed before it scored the trips has none itself. */
function CoveragePanel({ stats }: { stats: GlobalStats }) {
  return (
    <Panel title="Coverage">
      <div className="space-y-4">
        <ShareRows
          title="Nations"
          total={stats.nations_total}
          rows={[
            { label: 'Deal scores', value: stats.nations_live, color: LIVE_COLOR },
            { label: 'Warming up', value: stats.nations_warming, color: WARMING_COLOR },
            { label: 'No price', value: stats.nations_no_data, color: NO_DATA_COLOR },
            { label: 'Watched through a gateway city', value: stats.nations_gateway, color: GATEWAY_COLOR },
          ]}
        />
        <ShareRows
          title="Trips"
          total={stats.trips_total}
          rows={[
            { label: 'With a price', value: stats.trips_with_fares, color: PRICED_COLOR },
            { label: 'With a deal score', value: stats.trips_verified, color: LIVE_COLOR },
            { label: 'Warming up', value: stats.trips_warming, color: WARMING_COLOR },
          ]}
        />
        <p className="border-t border-line pt-3 text-xs text-ink-2">
          Deal scores ready for <Num>{formatPct(stats.baseline_maturity_pct)}</Num> of priced trips
        </p>
      </div>
    </Panel>
  )
}

// ---------------------------------------------------------------- 7. latency trend

/** One cell per run, oldest to newest; the runs table below carries every value as text. */
function RunRibbon({ runs }: { runs: readonly RunRecord[] }) {
  const counts = runs.reduce<Record<HealthStatus, number>>(
    (acc, r) => ({ ...acc, [r.status]: acc[r.status] + 1 }),
    { HEALTHY: 0, DEGRADED: 0, ERROR: 0 },
  )
  return (
    <div className="mt-4">
      <p className="mb-1.5 flex flex-wrap items-center gap-x-3 gap-y-1 text-2xs text-ink-3">
        <span>Run health, oldest to newest:</span>
        {HEALTH_STATUSES.map((s) => (
          <span key={s} className="inline-flex items-center gap-1">
            <HealthBadge status={s} />
            <span className="num text-ink-2">{counts[s]}</span>
          </span>
        ))}
      </p>
      <div className="flex h-3 gap-[2px]" aria-hidden>
        {runs.map((r) => (
          <span
            key={r.run_id}
            title={`${formatUtc(r.started_at)}: ${r.status.toLowerCase()}`}
            className="min-w-[2px] flex-1 rounded-[1px]"
            style={{ background: HEALTH_COLOR[r.status], opacity: r.status === 'HEALTHY' ? 0.45 : 1 }}
          />
        ))}
      </div>
    </div>
  )
}

// ---------------------------------------------------------------- 8. runs

const RUN_COLUMNS = [
  'Started (UTC)',
  'Took',
  'Mode',
  'Health',
  'Source',
  'Searches',
  'Trips checked',
  'With a price',
  'Latency p50 / p95',
  'Deals',
  'Alerts',
  'Stop',
]

function RunRow({ run }: { run: RunRecord }) {
  const [open, setOpen] = useState(false)
  const detailsId = useId()
  const cell = 'px-3 py-1.5 whitespace-nowrap text-ink-2'
  return (
    <>
      <tr data-testid="run-row" className="border-b border-line/60 hover:bg-raised">
        <td className="px-3 py-1.5 whitespace-nowrap">
          <button
            type="button"
            aria-expanded={open}
            aria-controls={detailsId}
            title="Show the reasons and notes of this run"
            onClick={() => setOpen((o) => !o)}
            className="inline-flex items-center gap-1 text-ink hover:text-select"
          >
            <ChevronRight aria-hidden className={cx('size-3.5 shrink-0 transition-transform', open && 'rotate-90')} />
            {formatUtc(run.started_at)}
          </button>
        </td>
        <td className={cx(cell, 'text-right')}>{formatSeconds(run.duration_s)}</td>
        <td className={cell}>{run.mode}</td>
        <td className="px-3 py-1.5 font-sans whitespace-nowrap">
          <HealthBadge status={run.status} />
        </td>
        <td className="px-3 py-1.5 font-sans whitespace-nowrap">
          <span className="inline-flex gap-2">
            {Object.keys(run.by_provider)
              .sort()
              .map((key) => (
                <span key={key} title={providerName(key)}>
                  <ProviderStatusBadge status={run.by_provider[key].status} />
                </span>
              ))}
          </span>
        </td>
        <td className={cx(cell, 'text-right')}>{`${formatInt(run.lookups.found)} of ${formatInt(run.lookups.attempted)}`}</td>
        <td className={cx(cell, 'text-right')}>{formatInt(run.lookups.trips_checked)}</td>
        <td className={cx(cell, 'text-right')}>{formatInt(run.lookups.trips_priced)}</td>
        <td className={cx(cell, 'text-right')}>
          {run.latency_ms.n > 0 ? `${formatLatency(run.latency_ms.p50)} / ${formatLatency(run.latency_ms.p95)}` : NOT_AVAILABLE}
        </td>
        <td className={cx(cell, 'text-right')}>{formatInt(run.deals_found)}</td>
        <td className={cx(cell, 'text-right')}>{formatInt(run.alerts_sent)}</td>
        <td className={cx(cell, 'font-sans')}>{stopReasonText(run.lookups.stop_reason)}</td>
      </tr>
      <tr id={detailsId} data-testid={`run-details-${run.run_id}`} hidden={!open} className="border-b border-line/60 bg-obsidian/40">
        <td colSpan={RUN_COLUMNS.length} className="px-3 py-2 font-sans text-xs text-ink-2">
          {run.reasons.length > 0 && (
            <div className="mb-2">
              <p className="text-2xs font-bold text-ink-3">Reasons</p>
              <ul className="list-inside list-disc">
                {run.reasons.map((r) => (
                  <li key={r}>{r}</li>
                ))}
              </ul>
            </div>
          )}
          <p className="text-2xs font-bold text-ink-3">Notes</p>
          {run.notes.length > 0 ? (
            <ul className="list-inside list-disc">
              {run.notes.map((n) => (
                <li key={n}>{n}</li>
              ))}
            </ul>
          ) : (
            <p>No notes</p>
          )}
        </td>
      </tr>
    </>
  )
}

function RunsTable({ runs }: { runs: readonly RunRecord[] }) {
  const newestFirst = [...runs].reverse()
  return (
    <div className="max-h-[32rem] overflow-auto overscroll-contain">
      <table className="w-full min-w-[60rem] border-collapse text-xs">
        <caption className="sr-only">Runs, newest first</caption>
        <thead className="sticky top-0 z-10 bg-panel text-2xs text-ink-3">
          <tr className="border-b border-line">
            {RUN_COLUMNS.map((c) => (
              <th key={c} scope="col" className="px-3 py-2 text-left font-normal whitespace-nowrap">
                {c}
              </th>
            ))}
          </tr>
        </thead>
        <tbody className="num">
          {newestFirst.map((r) => (
            <RunRow key={r.run_id} run={r} />
          ))}
        </tbody>
      </table>
    </div>
  )
}

// ---------------------------------------------------------------- view

interface TelemetryViewProps {
  telemetry: TelemetryDoc | null
  summary: SummaryBundle
  telemetryError: DataError | null
  onRetry: () => void
}

export default function TelemetryView({ telemetry, summary, telemetryError, onRetry }: TelemetryViewProps) {
  if (!telemetry) {
    if (telemetryError) return <LoadError title="Telemetry isn't available right now." error={telemetryError.message} onRetry={onRetry} />
    return <Loading label="Loading telemetry…" />
  }
  const providers = Object.keys(telemetry.providers).sort()
  return (
    <div className="mx-auto w-full max-w-[96rem] space-y-4 p-4" data-testid="telemetry-view">
      <h1 className="sr-only">Telemetry &amp; Health</h1>
      <Overview telemetry={telemetry} />
      <div className="grid gap-4 xl:grid-cols-[minmax(0,3fr)_minmax(20rem,2fr)]">
        <SchedulePanel telemetry={telemetry} summary={summary} />
        <div className="space-y-4">
          {providers.map((key) => (
            <ProviderPanel key={key} name={key} provider={telemetry.providers[key]} />
          ))}
        </div>
      </div>
      <div className="grid gap-4 xl:grid-cols-2">
        <SearchesPanel lookups={telemetry.lookups} />
        <FreshnessPanel freshness={telemetry.freshness} slots={summary.calendar.slots} />
      </div>
      <div className="grid gap-4 xl:grid-cols-[minmax(20rem,1fr)_minmax(0,2fr)]">
        <CoveragePanel stats={summary.stats} />
        <Panel title="Latency trend">
          <LatencyChart runs={telemetry.runs} />
          <RunRibbon runs={telemetry.runs} />
        </Panel>
      </div>
      <Panel title="Runs" aside={`${plural(telemetry.runs.length, 'run')}, newest first`}>
        <div className="-m-4">
          <RunsTable runs={telemetry.runs} />
        </div>
      </Panel>
    </div>
  )
}
