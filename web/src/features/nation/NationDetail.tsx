import { AlertTriangle, BadgeCheck, MapPinned } from 'lucide-react'
import type { ReactNode, RefObject } from 'react'
import type { CalendarBlock, CityDetail, NationBundle, NationCoverage, NationSummary, SummarySettings } from '../../types/bundles'
import { NoDataPill, WarmingPill } from '../../components/ui'
import { activeTripTypes } from '../../lib/deals'
import { byTripLine } from '../../lib/tripText'
import { CityCard } from './CityCard'

const COVERAGE_TITLES: Readonly<Record<NationCoverage, string>> = {
  LIVE: 'At least one trip of this nation has a deal score.',
  WARMING_UP: 'Trips of this nation have prices, but none has a deal score yet.',
  NO_DATA: 'No trip of this nation has a price.',
}

/** "Deal scores", "Warming up" or "No price" (§10.7). */
function CoveragePill({ coverage }: { coverage: NationCoverage }) {
  const title = COVERAGE_TITLES[coverage]
  if (coverage === 'LIVE') {
    return (
      <span
        title={title}
        className="inline-flex items-center gap-1 whitespace-nowrap rounded-full border border-ok/40 bg-ok/10 px-1.5 py-[3px] text-2xs leading-none text-ok"
      >
        <BadgeCheck aria-hidden className="size-3" strokeWidth={2.25} />
        Deal scores
      </span>
    )
  }
  return <span title={title}>{coverage === 'WARMING_UP' ? <WarmingPill>Warming up</WarmingPill> : <NoDataPill>No price</NoDataPill>}</span>
}

interface NationHeaderProps {
  nation: NationSummary
  /** The cities of the nation file; the lines per trip type need them, so they wait for the file. */
  cities: readonly CityDetail[] | null
  calendar: CalendarBlock
  settings: SummarySettings
  nowMs: number
  headingRef?: RefObject<HTMLHeadingElement | null>
}

function NationHeader({ nation, cities, calendar, settings, nowMs, headingRef }: NationHeaderProps) {
  const tripTypes = activeTripTypes(calendar)
  const linesId = `best-per-trip-${nation.iso2}`
  return (
    <header className="space-y-2.5 border-b border-line px-4 pt-3 pb-4">
      <div className="flex items-baseline gap-2.5 pr-9">
        <h2 ref={headingRef} tabIndex={-1} className="min-w-0 text-[1.375rem] leading-tight font-bold text-ink outline-none">
          {nation.name}
        </h2>
        <span className="num text-xs text-ink-3">{nation.iso2}</span>
      </div>
      <p className="flex flex-wrap items-center gap-x-2.5 gap-y-1 text-xs text-ink-2">
        <span>{nation.region === nation.continent ? nation.region : `${nation.region} · ${nation.continent}`}</span>
        <CoveragePill coverage={nation.coverage} />
      </p>
      <p className="text-2xs text-ink-3">
        Trips with a price <span className="num text-ink-2">{nation.trips_with_fares}</span> of{' '}
        <span className="num text-ink-2">{nation.trips_total}</span>
      </p>
      {nation.is_gateway && nation.gateway_note && (
        <p className="flex items-start gap-2 rounded border border-line bg-obsidian/60 px-2.5 py-2 text-xs text-ink-2">
          <MapPinned aria-hidden className="mt-px size-4 shrink-0 text-ink-3" />
          <span>
            <span className="font-bold text-ink">Gateway:</span> {nation.gateway_note}
          </span>
        </p>
      )}
      {nation.restricted && (
        <p className="flex items-start gap-2 rounded border border-caution/40 bg-caution/[0.06] px-2.5 py-2 text-xs text-ink-2">
          <AlertTriangle aria-hidden className="mt-px size-4 shrink-0 text-caution" />
          <span>
            <span className="font-bold text-caution">Restricted{nation.restriction_note ? ':' : '.'}</span> {nation.restriction_note}
          </span>
        </p>
      )}
      {cities && tripTypes.length > 0 && (
        <section aria-labelledby={linesId} className="space-y-1">
          <h3 id={linesId} className="text-2xs font-bold text-ink-3">
            Best price per trip type
          </h3>
          <ul className="space-y-0.5 text-xs text-ink-2">
            {tripTypes.map((t) => (
              <li key={t.trip}>{byTripLine(t, nation.by_trip[t.trip], cities, settings, nowMs)}</li>
            ))}
          </ul>
        </section>
      )}
    </header>
  )
}

interface NationDetailProps {
  /** The nation's row of summary.nations, equal to bundle.nation (§9.4); the header shows it while the file loads. */
  nation: NationSummary
  /** The nation file, or null while it loads or after it failed. */
  bundle: NationBundle | null
  calendar: CalendarBlock
  settings: SummarySettings
  /** The scrapes it takes to check every trip once (scrapesPerRound). */
  scrapes: number
  nowMs: number
  focusedCity: string | null
  onToggleCity: (code: string) => void
  headingRef?: RefObject<HTMLHeadingElement | null>
  /** Shown in place of the city cards while there is no nation file. */
  status?: ReactNode
}

/**
 * The drill-down of one nation (§10.7): the header with the best price per trip type, then one card per city.
 * The header stays mounted while the file loads, so keyboard focus on its heading survives the load.
 */
export function NationDetail({ nation, bundle, calendar, settings, scrapes, nowMs, focusedCity, onToggleCity, headingRef, status }: NationDetailProps) {
  return (
    <div className="nation-container" data-testid={`nation-detail-${nation.iso2}`}>
      <NationHeader
        nation={nation}
        cities={bundle?.cities ?? null}
        calendar={calendar}
        settings={settings}
        nowMs={nowMs}
        headingRef={headingRef}
      />
      {bundle ? (
        <ol aria-label={`Cities in ${nation.name}`} className="space-y-3 px-3 py-3">
          {bundle.cities.map((c) => (
            <li key={c.code}>
              <CityCard
                city={c}
                tripTypes={calendar.trip_types}
                settings={settings}
                scrapes={scrapes}
                nowMs={nowMs}
                focused={focusedCity === c.code}
                onToggleFocus={onToggleCity}
              />
            </li>
          ))}
        </ol>
      ) : (
        status
      )}
    </div>
  )
}
