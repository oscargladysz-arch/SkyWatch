import { Clock3, RotateCw } from 'lucide-react'
import type { ReactNode } from 'react'
import type { AirportHealth, HealthStatus, OriginInfo, ProviderHealth, RunRecord, SerpQuota, SummaryBundle, TelemetryDoc } from '../../types/bundles'
import { HealthBadge, HealthIcon, ProviderStatusBadge } from '../../components/ui'
import { NO_DATA_COLOR, WARMING_COLOR } from '../../lib/colors'
import type { DataError } from '../../lib/data'
import {
  formatCountdown,
  formatDuration,
  formatInt,
  formatLatency,
  formatPct,
  formatRelative,
  formatUtc,
} from '../../lib/format'
import { useNow } from '../../lib/hooks'
import { isStale, nextCronRun, parseCron } from '../../lib/schedule'
import { HEALTH_COLOR, cx } from '../../lib/status'
import { AVG_COLOR, LatencyChart } from './LatencyChart'

const LIVE_COLOR = '#4ADE80'
const GATEWAY_COLOR = '#94A3B8'

function Panel({ title, aside, children, className }: { title: string; aside?: ReactNode; children: ReactNode; className?: string }) {
  const id = `panel-${title.toLowerCase().replace(/[^a-z0-9]+/g, '-')}`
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

function Stat({ label, value, sub }: { label: string; value: ReactNode; sub?: ReactNode }) {
  return (
    <div className="min-w-0">
      <dt className="text-2xs text-ink-3">{label}</dt>
      <dd className="num text-[0.9375rem] text-ink">{value}</dd>
      {sub !== undefined && <dd className="num text-2xs text-ink-3">{sub}</dd>}
    </div>
  )
}

// ---------------------------------------------------------------- health overview

function HealthOverview({ telemetry }: { telemetry: TelemetryDoc }) {
  const now = useNow(1000)
  const { health, schedule, current } = telemetry
  const slot = parseCron(schedule.cron, schedule.cadence_hours)
  const stale = isStale(schedule.last_run_at, now, schedule.cadence_hours)
  const next = nextCronRun(now, slot)
  const color = HEALTH_COLOR[health.status]
  return (
    <section
      aria-label="Pipeline health"
      className="flex flex-wrap items-start gap-x-8 gap-y-4 rounded-md border bg-panel px-4 py-3.5"
      style={{ borderColor: `${color}55` }}
    >
      <div className="min-w-56 flex-1 space-y-1.5">
        <div className="flex flex-wrap items-center gap-2">
          <HealthBadge status={health.status} size="md" />
          {stale && (
            <span className="num inline-flex items-center gap-1 rounded-[3px] border border-caution/60 px-1.5 py-0.5 text-2xs font-bold text-caution">
              <Clock3 aria-hidden className="size-3" /> STALE: last run {formatRelative(schedule.last_run_at, now)}
            </span>
          )}
        </div>
        {health.reasons.length ? (
          <ul className="list-inside list-disc text-xs text-ink-2">
            {health.reasons.map((r) => (
              <li key={r}>{r}</li>
            ))}
          </ul>
        ) : (
          <p className="text-xs text-ink-2">All health checks passing on the latest run.</p>
        )}
      </div>
      <dl className="grid grid-cols-2 gap-x-8 gap-y-3 sm:grid-cols-4">
        <Stat label="Last run" value={formatRelative(schedule.last_run_at, now)} sub={formatUtc(schedule.last_run_at)} />
        <Stat label="Run duration" value={formatDuration(current?.duration_s)} sub={current ? `mode ${current.mode}` : undefined} />
        <Stat label="Next scheduled scrape" value={formatCountdown(next - now)} sub={`cron ${schedule.cron} UTC`} />
        <Stat
          label="Requests"
          value={current ? formatInt(current.requests.total) : '—'}
          sub={current ? `${formatPct(current.success_pct)} ok · ${current.requests.http_429} × 429` : undefined}
        />
      </dl>
    </section>
  )
}

/** One cell per run, oldest to newest; the runs table below carries every value as text. */
function RunRibbon({ runs }: { runs: readonly RunRecord[] }) {
  const counts = runs.reduce<Record<HealthStatus, number>>(
    (acc, r) => ({ ...acc, [r.status]: acc[r.status] + 1 }),
    { HEALTHY: 0, DEGRADED: 0, ERROR: 0 },
  )
  return (
    <div className="mt-4">
      <p className="mb-1.5 flex flex-wrap items-center gap-x-3 gap-y-1 text-2xs text-ink-3">
        <span>Run status, oldest to newest</span>
        {(['HEALTHY', 'DEGRADED', 'ERROR'] as const).map((s) => (
          <span key={s} className="inline-flex items-center gap-1">
            <HealthIcon status={s} className="size-3" />
            <span className="num text-ink-2">{counts[s]}</span> {s.toLowerCase()}
          </span>
        ))}
      </p>
      <div className="flex h-3 gap-[2px]" aria-hidden>
        {runs.map((r) => (
          <span
            key={r.run_id}
            title={`${formatUtc(r.started_at)}: ${r.status}`}
            className="min-w-[2px] flex-1 rounded-[1px]"
            style={{ background: HEALTH_COLOR[r.status], opacity: r.status === 'HEALTHY' ? 0.45 : 1 }}
          />
        ))}
      </div>
    </div>
  )
}

// ---------------------------------------------------------------- providers

function RequestBreakdown({ provider }: { provider: ProviderHealth }) {
  const r = provider.requests
  return (
    <dl className="grid grid-cols-3 gap-x-4 gap-y-2 sm:grid-cols-5">
      <Stat label="Requests" value={formatInt(r.total)} />
      <Stat label="OK" value={formatInt(r.ok)} />
      <Stat label="Errors" value={<span className={r.errors ? 'text-alert' : undefined}>{formatInt(r.errors)}</span>} />
      <Stat label="HTTP 429" value={<span className={r.http_429 ? 'text-caution' : undefined}>{formatInt(r.http_429)}</span>} />
      <Stat label="Retries" value={formatInt(r.retries)} />
    </dl>
  )
}

function QuotaMeter({ quota }: { quota: SerpQuota }) {
  const limit = Math.max(quota.provider_monthly_limit, 1)
  const used = quota.used_this_month
  const pct = Math.min(100, (used / limit) * 100)
  const capPct = Math.min(100, (quota.monthly_cap / limit) * 100)
  const severity = used >= quota.monthly_cap ? '#EF4444' : used >= quota.monthly_cap * 0.8 ? '#FBBF24' : AVG_COLOR
  return (
    <div>
      <div className="mb-1.5 flex items-baseline justify-between gap-2">
        <span className="text-2xs text-ink-3">Monthly searches ({quota.month})</span>
        <span className="num text-sm text-ink" data-testid="serp-quota">
          {formatInt(used)} / {formatInt(limit)}
        </span>
      </div>
      <div
        role="meter"
        aria-label="SerpApi searches used this month"
        aria-valuemin={0}
        aria-valuemax={limit}
        aria-valuenow={used}
        aria-valuetext={`${used} of ${limit} searches used; SkyWatch stops at ${quota.monthly_cap}`}
        className="relative h-2.5 rounded-full"
        style={{ background: `${AVG_COLOR}2e` }}
      >
        <div className="h-full rounded-full" style={{ width: `${pct}%`, background: severity }} />
        <span aria-hidden className="absolute -top-1 -bottom-1 w-0.5 rounded bg-ink" style={{ left: `calc(${capPct}% - 1px)` }} />
      </div>
      <div className="relative mt-1 h-4 text-2xs text-ink-3">
        <span className="num absolute -translate-x-1/2 whitespace-nowrap" style={{ left: `${capPct}%` }}>
          {quota.monthly_cap} cap
        </span>
      </div>
      <p className="mt-1 text-2xs text-ink-3">
        SkyWatch stops at the <span className="num text-ink-2">{quota.monthly_cap}</span> guard cap, below SerpApi&apos;s free{' '}
        <span className="num text-ink-2">{quota.provider_monthly_limit}</span>/month.
      </p>
    </div>
  )
}

function ProviderPanels({ telemetry, origins }: { telemetry: TelemetryDoc; origins: readonly string[] }) {
  const now = useNow(30_000)
  const { travelpayouts: tp, serpapi: sp } = telemetry.providers
  const nextOrigin = origins.length ? origins[sp.quota.next_origin_index % origins.length] : null
  return (
    <div className="space-y-4">
      <Panel title="Travelpayouts" aside={<ProviderStatusBadge status={tp.status} />}>
        <RequestBreakdown provider={tp} />
        <dl className="mt-3 grid grid-cols-2 gap-x-4 gap-y-2 border-t border-line pt-3">
          <Stat label="Latency avg / p95" value={`${formatLatency(tp.latency_ms.avg)} / ${formatLatency(tp.latency_ms.p95)}`} />
          <Stat label="Last OK" value={formatRelative(tp.last_ok_at, now)} sub={formatUtc(tp.last_ok_at)} />
        </dl>
        {tp.last_error && (
          <p className="mt-3 rounded border border-line bg-obsidian/50 px-2 py-1.5 text-2xs text-ink-2">
            <span className="text-ink-3">Last error: </span>
            <span className="num">{tp.last_error}</span>
          </p>
        )}
      </Panel>
      <Panel title="SerpApi" aside={<ProviderStatusBadge status={sp.status} />}>
        <QuotaMeter quota={sp.quota} />
        <dl className="mt-3 grid grid-cols-3 gap-x-4 gap-y-2 border-t border-line pt-3">
          <Stat label="Today" value={`${sp.quota.used_today} / ${sp.quota.daily_cap}`} sub={sp.quota.day} />
          <Stat label="Requests this run" value={formatInt(sp.requests.total)} sub={`${sp.requests.errors} errors`} />
          <Stat label="Next origin" value={nextOrigin ?? '—'} sub={`index ${sp.quota.next_origin_index}`} />
        </dl>
        {sp.last_error && <p className="mt-3 text-2xs text-ink-2">Last error: {sp.last_error}</p>}
      </Panel>
    </div>
  )
}

// ---------------------------------------------------------------- airports

function AirportCard({ origin, health }: { origin: OriginInfo; health: AirportHealth | undefined }) {
  if (!health) {
    return (
      <article className="rounded-md border border-line bg-panel p-3 text-xs text-ink-3" data-testid="airport-card">
        <span className="num font-bold text-ink">{origin.iata}</span> no telemetry
      </article>
    )
  }
  const share = health.routes_tracked ? (health.routes_with_fares / health.routes_tracked) * 100 : 0
  const verifiedShare = health.routes_tracked ? (health.routes_verified / health.routes_tracked) * 100 : 0
  return (
    <article aria-label={`${origin.iata} ${origin.short_name}`} data-testid="airport-card" className="rounded-md border border-line bg-panel p-3">
      <header className="mb-2.5 flex items-start justify-between gap-2">
        <div className="min-w-0">
          <p className="num text-base leading-tight font-bold text-ink">{origin.iata}</p>
          <p className="truncate text-2xs text-ink-3" title={origin.name}>
            {origin.short_name}
          </p>
        </div>
        <HealthBadge status={health.status} />
      </header>
      <dl className="grid grid-cols-2 gap-x-3 gap-y-2">
        <Stat label="Routes tracked" value={formatInt(health.routes_tracked)} sub={`${formatInt(health.routes_with_fares)} with fares`} />
        <Stat label="Avg latency" value={formatLatency(health.avg_latency_ms)} sub={`p95 ${formatLatency(health.p95_latency_ms)}`} />
        <Stat label="Requests" value={formatInt(health.requests)} sub={`${health.errors} error${health.errors === 1 ? '' : 's'}`} />
        <Stat label="Verified" value={formatInt(health.routes_verified)} sub={formatPct((health.routes_verified / Math.max(1, health.routes_with_fares)) * 100)} />
      </dl>
      <div className="mt-2.5 flex h-1.5 gap-[2px] overflow-hidden rounded-full bg-line" aria-hidden>
        <span style={{ width: `${verifiedShare}%`, background: LIVE_COLOR }} />
        <span style={{ width: `${Math.max(0, share - verifiedShare)}%`, background: WARMING_COLOR }} />
      </div>
    </article>
  )
}

// ---------------------------------------------------------------- coverage

function CoverageBreakdown({ telemetry }: { telemetry: TelemetryDoc }) {
  const c = telemetry.coverage
  const total = Math.max(c.nations_total, 1)
  const rows = [
    { label: 'Live Fares', value: c.live, color: LIVE_COLOR, note: 'any verified route' },
    { label: 'Warming Up', value: c.warming_up, color: WARMING_COLOR, note: 'fares, baseline < 7 days' },
    { label: 'Gateway Mapped', value: c.gateway_mapped, color: GATEWAY_COLOR, note: 'served via a neighbor’s airport' },
    { label: 'No Data', value: c.no_data, color: NO_DATA_COLOR, note: 'no current fare' },
  ]
  const exclusive = rows.filter((r) => r.label !== 'Gateway Mapped' && r.value > 0)
  return (
    <div className="space-y-4">
      <div>
        <p className="mb-1.5 text-2xs text-ink-3">
          All <span className="num text-ink-2">{c.nations_total}</span> nations by status
        </p>
        <div className="flex h-2 gap-[2px]" aria-hidden>
          {exclusive.map((r) => (
            <span key={r.label} className="first:rounded-l-full last:rounded-r-full" style={{ flexGrow: r.value, background: r.color }} />
          ))}
        </div>
      </div>
      <ul className="space-y-2.5" aria-label="Nation coverage">
        {rows.map((r) => (
          <li key={r.label} className="grid grid-cols-[7.5rem_minmax(0,1fr)_3rem] items-center gap-3 text-xs" data-testid="coverage-row">
            <span className="flex min-w-0 items-center gap-2">
              <span aria-hidden className="size-2 shrink-0 rounded-sm" style={{ background: r.color }} />
              <span className="truncate text-ink">{r.label}</span>
            </span>
            <span className="h-1.5 rounded-full bg-line" title={r.note}>
              <span className="block h-full rounded-full" style={{ width: `${(r.value / total) * 100}%`, background: r.color }} />
            </span>
            <span className="num text-right text-ink">{r.value}</span>
          </li>
        ))}
      </ul>
      <dl className="grid grid-cols-2 gap-x-4 gap-y-3 border-t border-line pt-3">
        <Stat
          label="Routes with fares"
          value={`${formatInt(c.routes_with_fares)} / ${formatInt(c.routes_total)}`}
          sub={formatPct((c.routes_with_fares / Math.max(1, c.routes_total)) * 100)}
        />
        <Stat label="Baseline maturity" value={formatPct(telemetry.baseline_maturity_pct)} sub={`${formatInt(c.routes_verified)} verified · ${formatInt(c.routes_warming)} warming`} />
        <Stat label="Cities" value={formatInt(c.cities_total)} sub="monitored" />
        <Stat label="Nations" value={formatInt(c.nations_total)} sub="tracked, zero omitted" />
      </dl>
    </div>
  )
}

// ---------------------------------------------------------------- runs log

function RunsTable({ runs }: { runs: readonly RunRecord[] }) {
  const rows = [...runs].reverse()
  return (
    <div className="max-h-[26rem] overflow-auto overscroll-contain">
      <table className="w-full min-w-[46rem] border-collapse text-xs">
        <caption className="sr-only">Recent scrape runs, newest first</caption>
        <thead className="sticky top-0 z-10 bg-panel text-2xs text-ink-3">
          <tr className="border-b border-line">
            <th scope="col" className="px-3 py-2 text-left font-normal">Started (UTC)</th>
            <th scope="col" className="px-3 py-2 text-right font-normal">Duration</th>
            <th scope="col" className="px-3 py-2 text-right font-normal">Requests</th>
            <th scope="col" className="px-3 py-2 text-right font-normal">Success</th>
            <th scope="col" className="px-3 py-2 text-right font-normal">Avg / P95</th>
            <th scope="col" className="px-3 py-2 text-right font-normal">Routes updated</th>
            <th scope="col" className="px-3 py-2 text-right font-normal">Deals found</th>
            <th scope="col" className="px-3 py-2 text-right font-normal">Alerts sent</th>
            <th scope="col" className="px-3 py-2 text-left font-normal">Status</th>
          </tr>
        </thead>
        <tbody className="num">
          {rows.map((r) => (
            <tr key={r.run_id} data-testid="run-row" className="border-b border-line/60 hover:bg-raised">
              <td className="px-3 py-1.5 whitespace-nowrap text-ink">{formatUtc(r.started_at)}</td>
              <td className="px-3 py-1.5 text-right text-ink-2">{formatDuration(r.duration_s)}</td>
              <td className="px-3 py-1.5 text-right text-ink-2">{formatInt(r.requests.total)}</td>
              <td className={cx('px-3 py-1.5 text-right', r.success_pct < 90 ? 'text-caution' : 'text-ink-2')}>{formatPct(r.success_pct)}</td>
              <td className="px-3 py-1.5 text-right whitespace-nowrap text-ink-2">
                {r.latency_ms.n ? `${r.latency_ms.avg} / ${r.latency_ms.p95}` : '—'}
              </td>
              <td className="px-3 py-1.5 text-right text-ink-2">{formatInt(r.routes_updated)}</td>
              <td className="px-3 py-1.5 text-right text-ink-2">{formatInt(r.deals_found)}</td>
              <td className="px-3 py-1.5 text-right text-ink-2">{formatInt(r.alerts_sent)}</td>
              <td className="px-3 py-1.5 font-sans" title={r.reasons.join('\n') || undefined}>
                <HealthBadge status={r.status} />
                {r.reasons[0] && <span className="ml-2 text-2xs text-ink-3">{r.reasons[0]}</span>}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

// ---------------------------------------------------------------- view

interface TelemetryViewProps {
  telemetry: TelemetryDoc | null
  summary: SummaryBundle | null
  telemetryError: DataError | null
  onRetry: () => void
}

export default function TelemetryView({ telemetry, summary, telemetryError, onRetry }: TelemetryViewProps) {
  if (!telemetry) {
    return (
      <div className="p-6 text-sm text-ink-2">
        {telemetryError ? (
          <div className="max-w-lg space-y-2">
            <p className="font-bold text-ink">Telemetry isn&apos;t available.</p>
            <p className="text-xs">
              {telemetryError.message}. The pipeline writes telemetry.json on every run; if it hasn&apos;t run yet, this view fills in after the first scrape.
            </p>
            <button type="button" onClick={onRetry} className="inline-flex items-center gap-1.5 rounded border border-line-strong px-2 py-1 text-xs text-ink hover:border-ink-3">
              <RotateCw aria-hidden className="size-3.5" /> Try again
            </button>
          </div>
        ) : (
          <p>Loading telemetry…</p>
        )}
      </div>
    )
  }
  const origins: OriginInfo[] =
    summary?.origins ??
    Object.keys(telemetry.airports).map((iata) => ({ iata, name: iata, short_name: iata, metro: '', lat: 0, lon: 0 }) as OriginInfo)
  return (
    <div className="mx-auto w-full max-w-[96rem] space-y-4 p-4" data-testid="telemetry-view">
      <h1 className="sr-only">Telemetry &amp; Health</h1>
      <HealthOverview telemetry={telemetry} />
      <div className="grid gap-4 xl:grid-cols-[minmax(0,2fr)_minmax(20rem,1fr)]">
        <Panel title="API latency trend" aside={`${telemetry.runs.length} runs`}>
          <LatencyChart runs={telemetry.runs} />
          <RunRibbon runs={telemetry.runs} />
        </Panel>
        <ProviderPanels telemetry={telemetry} origins={summary?.settings.origins ?? origins.map((o) => o.iata)} />
      </div>
      <section aria-labelledby="airports-title">
        <h2 id="airports-title" className="mb-2 text-xs font-bold text-ink">
          Home airports
        </h2>
        <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3 2xl:grid-cols-6">
          {origins.map((o) => (
            <AirportCard key={o.iata} origin={o} health={telemetry.airports[o.iata]} />
          ))}
        </div>
      </section>
      <div className="grid gap-4 xl:grid-cols-[minmax(20rem,1fr)_minmax(0,2fr)]">
        <Panel title="Coverage" aside="all tracked nations">
          <CoverageBreakdown telemetry={telemetry} />
        </Panel>
        <Panel title="Recent scrape runs" aside={`${telemetry.runs.length} runs, newest first`}>
          <div className="-m-4">
            <RunsTable runs={telemetry.runs} />
          </div>
        </Panel>
      </div>
    </div>
  )
}
