import { ChevronRight, Clock3 } from 'lucide-react'
import type { ReactNode } from 'react'
import type { SummaryBundle, TelemetryDoc } from '../types/bundles'
import type { DataError } from '../lib/data'
import { formatCountdown, formatInt, formatLatency, formatPct, formatRelative, formatUtc } from '../lib/format'
import { useNow } from '../lib/hooks'
import { isStale, nextCronRun, parseCron } from '../lib/schedule'
import { HEALTH_COLOR, cx } from '../lib/status'
import { HealthIcon } from './ui'

interface TelemetryStripProps {
  summary: SummaryBundle | null
  telemetry: TelemetryDoc | null
  telemetryError: DataError | null
  /** True while the Telemetry & Health view is open. */
  active: boolean
}

function Cell({ label, children, sub, className }: { label: string; children: ReactNode; sub?: ReactNode; className?: string }) {
  return (
    <div className={cx('min-w-0 border-line px-3 py-2 lg:border-l', className)}>
      <dt className="truncate text-2xs text-ink-3">{label}</dt>
      <dd className="num truncate text-[0.8125rem] leading-5 text-ink">{children}</dd>
      {sub !== undefined && <dd className="num truncate text-2xs text-ink-3">{sub}</dd>}
    </div>
  )
}

/**
 * Always-visible annunciator strip: a segmented readout across the top, like the
 * mode annunciator on a primary flight display. The whole strip opens Telemetry & Health.
 */
export function TelemetryStrip({ summary, telemetry, telemetryError, active }: TelemetryStripProps) {
  const now = useNow(1000)
  const cadence = telemetry?.schedule.cadence_hours ?? summary?.settings.cadence_hours ?? 6
  const cron = telemetry?.schedule.cron ?? summary?.settings.cron ?? '0 */6 * * *'
  const slot = parseCron(cron, cadence)
  const lastRun = telemetry?.schedule.last_run_at ?? telemetry?.current?.started_at ?? null
  const health = telemetry?.health.status ?? null
  const stale = telemetry !== null && isStale(lastRun, now, cadence)
  const current = telemetry?.current ?? null
  const nextRun = nextCronRun(now, slot)
  const maturity = telemetry?.baseline_maturity_pct ?? summary?.stats.baseline_maturity_pct ?? null
  const reasons = telemetry?.health.reasons ?? []
  const beaconColor = health ? HEALTH_COLOR[health] : '#7A8AA3'

  return (
    <section aria-label="Pipeline telemetry" className="relative border-b border-line bg-panel/60 has-[>a:hover]:bg-raised/70">
      <a
        href="#telemetry"
        aria-label="Open Telemetry & Health"
        aria-current={active ? 'page' : undefined}
        className="absolute inset-0 z-0 focus-visible:outline-offset-[-2px]"
      />
      <dl className="pointer-events-none relative z-10 grid grid-cols-2 sm:grid-cols-4 lg:grid-cols-[minmax(9.5rem,auto)_repeat(7,minmax(0,1fr))_auto]">
        <div className="col-span-2 flex min-w-0 items-center gap-2.5 px-4 py-2 sm:col-span-1">
          <span
            aria-hidden
            className={cx('size-2.5 shrink-0 rounded-full', health === 'HEALTHY' && !stale && 'beacon-live')}
            style={{ background: beaconColor, color: beaconColor, boxShadow: `0 0 10px ${beaconColor}` }}
          />
          <div className="min-w-0">
            <dt className="text-2xs text-ink-3">Pipeline health</dt>
            <dd className="flex items-center gap-1.5" title={reasons.length ? reasons.join('\n') : undefined}>
              {health ? (
                <span className="num inline-flex items-center gap-1 text-[0.8125rem] font-bold tracking-wide" style={{ color: beaconColor }}>
                  <HealthIcon status={health} />
                  {health}
                </span>
              ) : (
                <span className="text-[0.8125rem] text-ink-2">{telemetryError ? 'Telemetry unavailable' : 'Loading…'}</span>
              )}
              {stale && (
                <span
                  className="num inline-flex items-center gap-0.5 rounded-[3px] border border-caution/60 px-1 text-2xs font-bold text-caution"
                  title={`Last run is older than 2 × the ${cadence}h cadence`}
                >
                  <Clock3 aria-hidden className="size-3" strokeWidth={2.25} />
                  STALE
                </span>
              )}
            </dd>
          </div>
        </div>
        <Cell label="Last scrape" sub={formatUtc(lastRun)}>
          {formatRelative(lastRun, now)}
        </Cell>
        <Cell label="Scrape cadence" sub={`cron ${cron} UTC`}>
          Every {cadence}h
        </Cell>
        <Cell label="Next scrape in" sub={formatUtc(new Date(nextRun).toISOString())}>
          <span aria-live="off">{formatCountdown(nextRun - now)}</span>
        </Cell>
        <Cell label="Avg / P95 latency" sub={current ? `${formatInt(current.latency_ms.n)} timed requests` : undefined}>
          {current ? `${formatLatency(current.latency_ms.avg)} / ${formatLatency(current.latency_ms.p95)}` : '—'}
        </Cell>
        <Cell label="Scrape success" sub={current ? `${formatInt(current.requests.ok)} of ${formatInt(current.requests.total)} requests` : undefined}>
          {current ? formatPct(current.success_pct) : '—'}
        </Cell>
        <Cell label="Active routes tracked" sub={summary ? `${formatInt(summary.stats.routes_with_fares)} with fares` : undefined}>
          {summary ? formatInt(summary.stats.routes_total) : '—'}
        </Cell>
        <Cell label="Baseline maturity" sub={summary ? `${formatInt(summary.stats.routes_verified)} routes verified` : undefined}>
          {maturity !== null ? formatPct(maturity) : '—'}
        </Cell>
        <div className="col-span-2 hidden items-center gap-1 border-line px-4 text-2xs text-ink-2 sm:col-span-4 lg:col-span-1 lg:flex lg:border-l">
          Telemetry & Health
          <ChevronRight aria-hidden className="size-3.5" />
        </div>
      </dl>
    </section>
  )
}
