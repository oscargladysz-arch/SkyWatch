/**
 * Health (ARCHITECTURE.md §10.9): how the newest run went, the history of the runs, its searches, one part per source,
 * the freshness of the prices, coverage, how often prices are checked and every run.
 */
import { ChevronRight } from 'lucide-react'
import { useId, useState } from 'react'
import type {
  Freshness,
  GlobalStats,
  LookupStats,
  OutcomeCounts,
  ProviderHealth,
  RunRecord,
  SlotInfo,
  SummaryBundle,
  TelemetryDoc,
} from '../../types/bundles'
import { LoadError, Loading } from '../../components/DataState'
import { Facts, Section, Sheet, Table } from '../../components/sheet'
import { HealthIcon } from '../../components/ui'
import type { DataError } from '../../lib/data'
import {
  NOT_AVAILABLE,
  formatHours,
  formatInt,
  formatLatency,
  formatMinutes,
  formatPct,
  formatRelative,
  formatSeconds,
  formatUtc,
  plural,
} from '../../lib/format'
import { useNow } from '../../lib/hooks'
import { isStale, nextScrape, nextScrapeSentence, parseCron, scrapeMinutes, staleTitle } from '../../lib/schedule'
import {
  HEALTH_LABEL,
  OUTCOME_LABELS,
  PROVIDER_LABEL,
  PROVIDER_SENTENCE,
  PROVIDER_TONE,
  cx,
  providerName,
  reasonText,
  stopReasonText,
  whatToExpect,
} from '../../lib/status'
import { statusLine } from '../../lib/statusLine'
import { RunHistory } from './RunHistory'

/** Relative times ("2 h 14 min ago") count from a clock that ticks every 30 seconds. */
const CLOCK_MS = 30_000

// ---------------------------------------------------------------- the newest run

function Head({ telemetry, summary }: { telemetry: TelemetryDoc; summary: SummaryBundle }) {
  const nowMs = useNow(CLOCK_MS)
  const { health, current, schedule, mode } = telemetry
  const { icon, word } = statusLine(summary, telemetry, null, nowMs)
  const next = nextScrapeSentence(nextScrape(schedule, mode, nowMs))
  return (
    <header className="flex flex-col gap-2 md:gap-1.5">
      <div className="flex items-center gap-3 md:gap-4">
        <HealthIcon status={icon} className="size-7 md:size-9" />
        <h2 className="text-2xl font-bold md:text-4xl">{word}</h2>
      </div>
      <div className="flex max-w-[80ch] flex-col gap-2 md:pl-13">
        {health.reasons.length > 0 && (
          <ul className="list-disc pl-5">
            {health.reasons.map((r) => (
              <li key={r}>{reasonText(r)}</li>
            ))}
          </ul>
        )}
        {isStale(schedule, mode, nowMs) && <p>{staleTitle(schedule.cadence_hours)}</p>}
        <p className="text-ink-2">
          {`The newest run started ${formatUtc(current.started_at)} (${formatRelative(current.started_at, nowMs)}) and took ${formatSeconds(current.duration_s)}, in ${current.mode} mode.`}
          {next !== null && ` ${next}`}
        </p>
      </div>
    </header>
  )
}

// ---------------------------------------------------------------- searches

/** What came of the searches, with the color of each part of the bar. */
const OUTCOMES: ReadonlyArray<readonly [Exclude<keyof OutcomeCounts, 'attempted'>, string]> = [
  ['found', 'bg-typical'],
  ['empty', 'bg-rest'],
  ['invalid', 'bg-slow'],
  ['errors', 'bg-alert'],
]

function Searches({ lookups: l }: { lookups: LookupStats }) {
  const facts = [
    { name: OUTCOME_LABELS.attempted, value: formatInt(l.attempted) },
    { name: 'Extra searches', value: formatInt(l.follow_ups) },
    { name: 'Trips checked', value: l.trips_checked === 0 ? '0' : `${formatInt(l.trips_checked)}, ${formatInt(l.trips_priced)} with a price` },
    { name: 'Median answer time', value: l.found + l.empty > 0 ? formatLatency(l.median_answer_ms) : NOT_AVAILABLE },
    { name: 'Stopped', value: stopReasonText(l.stop_reason) },
    { name: 'Time used', value: formatSeconds(l.loop_seconds) },
  ]
  return (
    <Section title="Searches in the newest run">
      <div aria-hidden className="flex h-6 gap-0.5 overflow-hidden rounded-xs bg-cloud">
        {OUTCOMES.map(([key, color]) => l[key] > 0 && <span key={key} className={cx('min-w-1 basis-0', color)} style={{ flexGrow: l[key] }} />)}
      </div>
      <ul className="flex flex-wrap gap-x-6 gap-y-1.5">
        {OUTCOMES.map(([key, color]) => (
          <li key={key} className="flex items-center gap-2">
            <span aria-hidden className={cx('size-2.5 rounded-xs', color)} />
            <span>
              <b>{formatInt(l[key])}</b> {OUTCOME_LABELS[key]}
            </span>
          </li>
        ))}
      </ul>
      <Facts facts={facts} />
    </Section>
  )
}

// ---------------------------------------------------------------- sources

function Source({ name, provider }: { name: string; provider: ProviderHealth }) {
  const nowMs = useNow(CLOCK_MS)
  const { status, requests: r, latency_ms: l } = provider
  const tone = PROVIDER_TONE[status]
  const answerTime = (ms: number) => (l.n > 0 ? formatLatency(ms) : NOT_AVAILABLE)
  return (
    <Section title={providerName(name)}>
      <p className="flex gap-2">
        <HealthIcon status={tone === 'NEUTRAL' ? null : tone} className="mt-0.75 size-3.5" />
        <span>
          <b>{PROVIDER_LABEL[status]}.</b> {PROVIDER_SENTENCE[status]}
        </span>
      </p>
      <Facts
        facts={[
          provider.last_ok_at === null
            ? { name: 'Last answer', value: 'never' }
            : { name: 'Last answer', value: formatRelative(provider.last_ok_at, nowMs), title: formatUtc(provider.last_ok_at) },
          { name: 'Last error', value: provider.last_error ?? 'none' },
          { name: 'Requests', value: `${formatInt(r.total)}: ${formatInt(r.ok)} OK, ${plural(r.errors, 'error')}` },
          { name: 'Too many requests (HTTP 429)', value: formatInt(r.http_429) },
          { name: 'Answer time, typical (p50)', value: answerTime(l.p50) },
          { name: 'Answer time, slow (p95)', value: answerTime(l.p95) },
          { name: 'Longest answer', value: answerTime(l.max) },
        ]}
      />
    </Section>
  )
}

// ---------------------------------------------------------------- freshness

/** The slots of by_slot: the active slots in calendar order, then any other slot id in key order. */
function slotRows(freshness: Freshness, slots: readonly SlotInfo[]): Array<{ id: string; label: string }> {
  const known = slots.filter((s) => Object.hasOwn(freshness.by_slot, s.id)).map((s) => ({ id: s.id, label: s.label }))
  const other = Object.keys(freshness.by_slot)
    .filter((id) => !slots.some((s) => s.id === id))
    .sort()
    .map((id) => ({ id, label: id }))
  return [...known, ...other]
}

const FRESHNESS_COLUMNS = [
  { label: 'Trip' },
  { label: 'Trips' },
  { label: 'With a price' },
  { label: 'Checked in 7 days', wide: true },
  { label: 'Never checked', wide: true },
  { label: 'Last check failed', wide: true },
  { label: 'Median age' },
]

function FreshnessParts({ freshness: f, slots }: { freshness: Freshness | null; slots: readonly SlotInfo[] }) {
  if (f === null) {
    return (
      <Section title="How fresh the prices are">
        <p>Freshness is not known yet. It appears after the first scrape that saves its prices.</p>
      </Section>
    )
  }
  return (
    <div className="grid gap-x-16 gap-y-8 lg:grid-cols-[minmax(0,1fr)_minmax(0,2fr)]">
      <Section title="How fresh the prices are">
        <Facts
          facts={[
            { name: 'Trips with a price', value: `${formatInt(f.trips_with_price)} of ${formatInt(f.trips_total)}` },
            { name: 'Checked in the last 24 hours', value: formatInt(f.checked_1d) },
            { name: 'Checked in the last 3 days', value: formatInt(f.checked_3d) },
            { name: 'Checked in the last 7 days', value: formatInt(f.checked_7d) },
            { name: 'Never checked', value: formatInt(f.never_checked) },
            { name: 'Last check failed', value: formatInt(f.last_try_failed) },
            { name: 'Median age of prices', value: formatHours(f.median_age_hours) },
          ]}
        />
      </Section>
      <Section title="Per trip, as of the newest run that saved its prices">
        <Table
          caption="Freshness per trip"
          columns={FRESHNESS_COLUMNS}
          rows={slotRows(f, slots).map(({ id, label }) => {
            const c = f.by_slot[id]
            const counts = [c.trips_total, c.trips_with_price, c.checked_7d, c.never_checked, c.last_try_failed]
            return { id, cells: [label, ...counts.map((n) => formatInt(n)), formatHours(c.median_age_hours)] }
          })}
        />
      </Section>
    </div>
  )
}

// ---------------------------------------------------------------- coverage

function Shares({ title, total, rows }: { title: string; total: number; rows: ReadonlyArray<readonly [string, number]> }) {
  return (
    <div>
      <h4 className="pb-1 font-bold">{`${title}, of ${formatInt(total)}`}</h4>
      <ul>
        {rows.map(([label, value]) => (
          <li key={label} data-testid="coverage-row" className="grid grid-cols-[10.5rem_minmax(0,1fr)_2.5rem] items-center gap-3 py-1.25">
            <span>{label}</span>
            <span aria-hidden className="h-3 overflow-hidden rounded-[3px] bg-cloud">
              <span className="block h-full rounded-[3px] bg-typical" style={{ width: `${(value / Math.max(total, 1)) * 100}%` }} />
            </span>
            <b className="text-right">{formatInt(value)}</b>
          </li>
        ))}
      </ul>
    </div>
  )
}

/** The counts of the summary, like those of the status line: a run that failed before it scored the trips has none itself. */
function Coverage({ stats: s }: { stats: GlobalStats }) {
  return (
    <Section title="Coverage">
      <Shares
        title="Nations"
        total={s.nations_total}
        rows={[
          ['Deal scores', s.nations_live],
          ['Warming up', s.nations_warming],
          ['No price', s.nations_no_data],
          ['Through a gateway city', s.nations_gateway],
        ]}
      />
      <Shares
        title="Trips"
        total={s.trips_total}
        rows={[
          ['With a price', s.trips_with_fares],
          ['With a deal score', s.trips_verified],
          ['Warming up', s.trips_warming],
        ]}
      />
      <p className="text-ink-2">Deal scores are ready for {formatPct(s.baseline_maturity_pct)} of the trips with a price.</p>
    </Section>
  )
}

// ---------------------------------------------------------------- the schedule

function HowOften({ schedule }: { schedule: TelemetryDoc['schedule'] }) {
  const slot = parseCron(schedule.cron)
  const trigger =
    slot !== null && slot.everyHours === 1
      ? `GitHub starts the scrape workflow at minute ${slot.minute} of every hour, but it starts only one to five of these 24 hourly runs a day, so the time between scrapes varies.`
      : `GitHub starts the scrape workflow on the schedule ${schedule.cron} (UTC), but it does not start every scheduled run, so the time between scrapes varies.`
  return (
    <Section title="How often prices are checked">
      <p>{`SkyWatch looks for new prices about every ${plural(schedule.cadence_hours, 'hour')}. ${trigger}`}</p>
      <p>
        {`A scheduled run scrapes only when the newest scrape that counts started at least ${formatMinutes(scrapeMinutes(schedule.cadence_hours, schedule.tolerance_minutes))} ago. Otherwise it ends within seconds and changes nothing. A run you start by hand always scrapes.`}
      </p>
      <p>
        A scrape counts when its searches were answered, when the source stopped it, or when searching was switched off. A run that
        got no answer at all does not count, so the next hourly run tries again.
      </p>
    </Section>
  )
}

// ---------------------------------------------------------------- runs

/** The columns of the runs; `title` says in full what a short head means. */
const RUN_COLUMNS: ReadonlyArray<{ label: string; title?: string; right?: boolean }> = [
  { label: 'Started (UTC)' },
  { label: 'Took', right: true },
  { label: 'Mode' },
  { label: 'Health' },
  { label: 'Source' },
  { label: 'Searches', title: 'Searches that found a price, of all searches', right: true },
  { label: 'Checked', title: 'Trips checked', right: true },
  { label: 'Priced', title: 'Trips checked that have a price', right: true },
  { label: 'p50 / p95', title: 'Typical and slow answer time', right: true },
  { label: 'Deals', right: true },
  { label: 'Alerts', right: true },
  { label: 'Stop', title: 'Why the searches stopped' },
]

function TextList({ title, items, none }: { title: string; items: readonly string[]; none: string }) {
  return (
    <div className="max-w-[80ch]">
      <h4 className="text-xs font-bold">{title}</h4>
      {items.length === 0 ? (
        <p>{none}</p>
      ) : (
        <ul>
          {items.map((text) => (
            <li key={text}>{text}</li>
          ))}
        </ul>
      )}
    </div>
  )
}

function RunRow({ run }: { run: RunRecord }) {
  const [open, setOpen] = useState(false)
  const detailsId = useId()
  const { lookups: l, latency_ms: t } = run
  const sources = Object.keys(run.by_provider).sort()
  const cells = [
    formatSeconds(run.duration_s),
    run.mode,
    <span key="health" className="flex items-center gap-1.5">
      <HealthIcon status={run.status} className="size-3.5" />
      {HEALTH_LABEL[run.status]}
    </span>,
    sources.map((key) => `${providerName(key)} ${run.by_provider[key].status === 'ok' ? 'OK' : PROVIDER_LABEL[run.by_provider[key].status].toLowerCase()}`).join(', '),
    `${formatInt(l.found)} of ${formatInt(l.attempted)}`,
    formatInt(l.trips_checked),
    formatInt(l.trips_priced),
    t.n > 0 ? `${formatLatency(t.p50)} / ${formatLatency(t.p95)}` : NOT_AVAILABLE,
    formatInt(run.deals_found),
    formatInt(run.alerts_sent),
    stopReasonText(l.stop_reason),
  ]
  return (
    <>
      <tr data-testid="run-row" className="h-10 border-b border-line">
        <th scope="row" className="text-left">
          <button
            type="button"
            aria-expanded={open}
            aria-controls={detailsId}
            title="Show the reasons and notes of this run"
            onClick={() => setOpen((o) => !o)}
            className="flex min-h-10 items-center gap-1.5 font-bold whitespace-nowrap hover:underline"
          >
            <ChevronRight aria-hidden className={cx('size-3.5 shrink-0 transition-transform', open && 'rotate-90')} />
            {formatUtc(run.started_at).replace(' UTC', '')}
          </button>
        </th>
        {cells.map((cell, i) => (
          <td key={RUN_COLUMNS[i + 1].label} className={cx('pl-4 whitespace-nowrap', RUN_COLUMNS[i + 1].right && 'text-right')}>
            {cell}
          </td>
        ))}
      </tr>
      <tr id={detailsId} data-testid={`run-details-${run.run_id}`} hidden={!open} className="border-b border-line bg-cloud">
        <td colSpan={RUN_COLUMNS.length} className="px-5 py-3">
          <div className="flex flex-wrap gap-x-12 gap-y-2">
            {run.reasons.length > 0 && <TextList title="Reasons" items={run.reasons.map(reasonText)} none="" />}
            <TextList title="Notes" items={run.notes} none="No notes" />
          </div>
        </td>
      </tr>
    </>
  )
}

function Runs({ runs }: { runs: readonly RunRecord[] }) {
  return (
    <Section title="Runs, newest first">
      <p className="text-ink-2">
        <span className="xl:hidden">The table scrolls sideways. </span>Select a run to read its reasons and notes.
      </p>
      <div className="relative max-h-[36rem] overflow-auto overscroll-x-contain">
        <table className="w-full min-w-[76rem] border-collapse">
          <caption className="sr-only">Runs, newest first</caption>
          <thead className="sticky top-0 z-10 bg-hull text-xs text-ink-2 shadow-[inset_0_-1px_0_var(--color-ink)]">
            <tr className="h-8">
              {RUN_COLUMNS.map(({ label, title, right }, i) => (
                <th key={label} scope="col" title={title} className={cx('font-normal whitespace-nowrap', i > 0 && 'pl-4', right ? 'text-right' : 'text-left')}>
                  {label}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {[...runs].reverse().map((r) => (
              <RunRow key={r.run_id} run={r} />
            ))}
          </tbody>
        </table>
      </div>
    </Section>
  )
}

// ---------------------------------------------------------------- the page

interface TelemetryViewProps {
  telemetry: TelemetryDoc | null
  summary: SummaryBundle
  telemetryError: DataError | null
  onRetry: () => void
}

export default function TelemetryView({ telemetry, summary, telemetryError, onRetry }: TelemetryViewProps) {
  if (!telemetry) {
    if (telemetryError) return <LoadError title="The health data isn't available right now." error={telemetryError.message} onRetry={onRetry} />
    return <Loading label="Loading telemetry…" />
  }
  const { runs, lookups, providers, freshness, schedule } = telemetry
  return (
    <Sheet testId="telemetry-view">
      <Head telemetry={telemetry} summary={summary} />
      <Section title={runs.length === 1 ? 'The last run' : `The last ${runs.length} runs`}>
        <RunHistory runs={runs} />
      </Section>
      <div className="grid gap-x-16 gap-y-8 lg:grid-cols-2">
        <Searches lookups={lookups} />
        <div className="flex min-w-0 flex-col gap-8">
          {Object.keys(providers)
            .sort()
            .map((key) => (
              <Source key={key} name={key} provider={providers[key]} />
            ))}
        </div>
      </div>
      <FreshnessParts freshness={freshness} slots={summary.calendar.slots} />
      <div className="grid gap-x-16 gap-y-8 lg:grid-cols-3">
        <Coverage stats={summary.stats} />
        <HowOften schedule={schedule} />
        <Section title="What to expect">
          <Facts facts={whatToExpect(summary.stats.trips_total, summary.settings, lookups)} />
        </Section>
      </div>
      <Runs runs={runs} />
    </Sheet>
  )
}
