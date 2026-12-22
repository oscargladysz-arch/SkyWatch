import { ChevronRight } from 'lucide-react'
import type { ReactNode } from 'react'
import type { SummaryBundle, TelemetryDoc } from '../types/bundles'
import type { DataError } from '../lib/data'
import { NOT_AVAILABLE, formatInt, formatPct, formatRelative, formatUtc, plural } from '../lib/format'
import { useNow } from '../lib/hooks'
import { isStale, nextScrape, nextScrapeSentence, nextScrapeShort } from '../lib/schedule'
import { HEALTH_COLOR, cx, providerName, stopReasonText } from '../lib/status'
import { HealthBadge, ProviderStatusBadge, StaleTag } from './ui'

interface TelemetryStripProps {
  summary: SummaryBundle
  telemetry: TelemetryDoc | null
  telemetryError: DataError | null
  /** True while the Telemetry & Health view is open. */
  active: boolean
}

const LOADING = 'Loading…'
/** Relative times ("2h 14m ago") and the next scrape count from a clock that ticks every 15 seconds. */
const CLOCK_MS = 15_000
const DAY_MS = 24 * 3_600_000
/** The beacon without telemetry (ink-3). */
const NO_HEALTH_COLOR = '#7A8AA3'

/**
 * The cells sit above the link that covers the strip and let clicks through to it. An element with a title takes
 * pointer events back, so that its title shows on hover; this copy of the link inside it takes the clicks.
 */
function LinkUnderTitle() {
  return <a href="#telemetry" tabIndex={-1} aria-hidden className="absolute inset-0" />
}

// Only the single row of wide screens cuts long values off; narrower grids wrap them, because a phone has no
// hover to show the rest.
function Cell({ label, children, sub, title }: { label: string; children: ReactNode; sub?: ReactNode; title?: string }) {
  return (
    <div className={cx('min-w-0 border-line px-3 py-2 xl:border-l', title !== undefined && 'pointer-events-auto relative')} title={title}>
      <dt className="text-2xs text-ink-3 xl:truncate">{label}</dt>
      <dd className="num text-[0.8125rem] leading-5 text-ink xl:truncate">
        {children}
        {title !== undefined && <LinkUnderTitle />}
      </dd>
      {sub !== undefined && <dd className="text-2xs text-ink-3 xl:truncate">{sub}</dd>}
    </div>
  )
}

function HealthCell({ telemetry, telemetryError, nowMs }: { telemetry: TelemetryDoc | null; telemetryError: DataError | null; nowMs: number }) {
  const health = telemetry?.health ?? null
  const stale = telemetry !== null && isStale(telemetry.schedule, telemetry.mode, nowMs)
  const beacon = health ? HEALTH_COLOR[health.status] : NO_HEALTH_COLOR
  const missing = telemetryError?.kind === 'upgrade' ? 'Telemetry is being upgraded' : 'Telemetry unavailable'
  return (
    <div className="col-span-2 flex min-w-0 items-center gap-2.5 px-4 py-2 sm:col-span-1">
      <span
        aria-hidden
        className={cx('size-2.5 shrink-0 rounded-full', health?.status === 'HEALTHY' && !stale && 'beacon-live')}
        style={{ background: beacon, color: beacon, boxShadow: `0 0 10px ${beacon}` }}
      />
      <div className="min-w-0">
        <dt className="text-2xs text-ink-3">Health</dt>
        <dd className="flex items-center gap-1.5">
          {telemetry && health ? (
            <>
              <HealthBadge status={health.status} size="md" />
              {stale && (
                <span className="pointer-events-auto relative">
                  <StaleTag cadenceHours={telemetry.schedule.cadence_hours}>
                    <LinkUnderTitle />
                  </StaleTag>
                </span>
              )}
            </>
          ) : (
            <span className="text-[0.8125rem] text-ink-2">{telemetryError ? missing : LOADING}</span>
          )}
        </dd>
        {health && health.reasons.length > 0 && (
          <dd className="pointer-events-auto relative text-2xs text-ink-3 xl:truncate" title={health.reasons.join('\n')}>
            {health.reasons[0]}
            <LinkUnderTitle />
          </dd>
        )}
      </div>
    </div>
  )
}

/**
 * Always-visible annunciator strip (ARCHITECTURE.md §10.4): a segmented readout across the top, like the
 * mode annunciator on a primary flight display. The whole strip opens Telemetry & Health.
 */
export function TelemetryStrip({ summary, telemetry, telemetryError, active }: TelemetryStripProps) {
  const nowMs = useNow(CLOCK_MS)
  const { stats } = summary
  const prices = summary.globe.arcs // every trip with a price
  const checkedToday = prices.filter((t) => nowMs - Date.parse(t.observed_at) < DAY_MS).length
  // Without telemetry and after an error, the strip keeps only the cells that come from the summary.
  const showTelemetryCells = telemetry !== null || telemetryError === null
  const next = telemetry ? nextScrape(telemetry.schedule, telemetry.mode, nowMs) : null
  const providers = telemetry ? Object.keys(telemetry.providers).sort() : []
  const lookups = telemetry?.lookups ?? null
  const searched = lookups ? `${plural(lookups.trips_checked, 'trip')} checked · ${stopReasonText(lookups.stop_reason)}` : undefined

  return (
    <section aria-label="Pipeline telemetry" className="relative border-b border-line bg-panel/60 has-[a:hover]:bg-raised/70">
      <a
        href="#telemetry"
        aria-label="Open Telemetry & Health"
        aria-current={active ? 'page' : undefined}
        className="absolute inset-0 z-0 focus-visible:outline-offset-[-2px]"
      />
      <dl className="pointer-events-none relative z-10 grid grid-cols-2 sm:grid-cols-4 xl:grid-cols-[minmax(10rem,auto)_repeat(6,minmax(0,auto))_auto]">
        <HealthCell telemetry={telemetry} telemetryError={telemetryError} nowMs={nowMs} />
        {showTelemetryCells && (
          <>
            <Cell label="Last scrape" sub={telemetry ? formatUtc(telemetry.schedule.last_run_at) : undefined}>
              {telemetry ? formatRelative(telemetry.schedule.last_run_at, nowMs) : LOADING}
            </Cell>
            <Cell
              label="Next scrape"
              title={next ? (nextScrapeSentence(next) ?? undefined) : undefined}
              sub={next && next.kind !== 'none' ? "at GitHub's next hourly trigger" : undefined}
            >
              {telemetry && next ? nextScrapeShort(next, telemetry.mode) : LOADING}
            </Cell>
            <Cell label="Searches" sub={searched} title={searched}>
              {lookups ? `${formatInt(lookups.found)} of ${formatInt(lookups.attempted)} found a price` : LOADING}
            </Cell>
          </>
        )}
        <Cell label="Trips priced" sub={prices.length > 0 ? `${formatInt(checkedToday)} checked in the last 24 hours` : undefined}>
          {`${formatInt(stats.trips_with_fares)} of ${formatInt(stats.trips_total)}`}
        </Cell>
        <Cell label="Deal scores" sub={`${formatPct(stats.baseline_maturity_pct)} of priced trips`}>
          {plural(stats.trips_verified, 'trip')}
        </Cell>
        {showTelemetryCells && (
          <Cell
            label="Source"
            sub={
              telemetry && providers.length > 0 ? (
                <span className="inline-flex gap-2">
                  {providers.map((key) => (
                    <ProviderStatusBadge key={key} status={telemetry.providers[key].status} />
                  ))}
                </span>
              ) : undefined
            }
          >
            <span className="font-sans">{telemetry ? providers.map(providerName).join(' · ') || NOT_AVAILABLE : LOADING}</span>
          </Cell>
        )}
        <div className="hidden items-center gap-1 border-line px-4 text-2xs text-ink-2 xl:col-[-2/-1] xl:flex xl:border-l">
          Telemetry &amp; Health
          <ChevronRight aria-hidden className="size-3.5" />
        </div>
      </dl>
    </section>
  )
}
