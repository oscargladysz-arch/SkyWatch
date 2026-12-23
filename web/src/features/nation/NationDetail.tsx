import type { ReactNode, RefObject } from 'react'
import type { CalendarBlock, CityDetail, NationBundle, NationSummary, SummarySettings, TripTypeInfo } from '../../types/bundles'
import { Note, Verdict } from '../../components/ui'
import { activeTripTypes } from '../../lib/deals'
import { formatUsd } from '../../lib/format'
import { byTripRow, nationText } from '../../lib/tripText'
import { CityCard } from './CityCard'

interface BestPriceProps {
  typeInfo: TripTypeInfo
  nation: NationSummary
  cities: readonly CityDetail[]
  requiredDays: number
  nowMs: number
}

/** The cheapest trip of one type: its dates and age, price and verdict, or why there is none. */
function BestPrice({ typeInfo, nation, cities, requiredDays, nowMs }: BestPriceProps) {
  const { kind, trip, detail } = byTripRow(typeInfo, nation.by_trip[typeInfo.trip], cities, nowMs)
  return (
    <li className="flex min-h-12 items-center gap-2 border-t border-line py-1">
      <span className="flex min-w-0 flex-1 flex-col">
        <span>{typeInfo.label}</span>
        {detail !== null && <span className="text-xs text-ink-2">{detail}</span>}
      </span>
      {trip !== null && <b className="text-lg">{formatUsd(trip.price_usd)}</b>}
      {kind !== 'too-far' && <Verdict trip={trip} requiredDays={requiredDays} />}
    </li>
  )
}

interface NationHeaderProps {
  nation: NationSummary
  /** The cities of the nation file; the rows per trip type need them, so they wait for the file. */
  cities: readonly CityDetail[] | null
  calendar: CalendarBlock
  settings: SummarySettings
  nowMs: number
  headingRef?: RefObject<HTMLHeadingElement | null>
}

function NationHeader({ nation, cities, calendar, settings, nowMs, headingRef }: NationHeaderProps) {
  const tripTypes = activeTripTypes(calendar)
  const rowsId = `best-per-trip-${nation.iso2}`
  return (
    <header className="flex flex-col gap-2.5">
      <div className="flex flex-wrap items-baseline gap-x-2.5 pr-12">
        <h2 ref={headingRef} tabIndex={-1} className="min-w-0 text-4xl font-bold outline-none">
          {nation.name}
        </h2>
        <span className="text-ink-2">{nation.iso2}</span>
      </div>
      <p>{nationText(nation)}</p>
      {nation.is_gateway && nation.gateway_note && <Note lead="Gateway">{nation.gateway_note}</Note>}
      {nation.restricted && (
        <Note lead="Restricted" caution>
          {nation.restriction_note ?? ''}
        </Note>
      )}
      {cities && tripTypes.length > 0 && (
        <section aria-labelledby={rowsId}>
          <h3 id={rowsId} className="pb-1 font-bold">
            Best price per trip type
          </h3>
          <ul>
            {tripTypes.map((t) => (
              <BestPrice key={t.trip} typeInfo={t} nation={nation} cities={cities} requiredDays={settings.min_baseline_days} nowMs={nowMs} />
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
  /** Shown in place of the cities while there is no nation file. */
  status?: ReactNode
}

/**
 * One nation (§10.7): the header with the best price per trip type, then its cities with their trips.
 * The header stays mounted while the file loads, so keyboard focus on its heading survives the load.
 */
export function NationDetail({ nation, bundle, calendar, settings, scrapes, nowMs, focusedCity, onToggleCity, headingRef, status }: NationDetailProps) {
  return (
    <div className="flex flex-col gap-5 p-4 sm:px-6 sm:py-5" data-testid={`nation-detail-${nation.iso2}`}>
      <NationHeader
        nation={nation}
        cities={bundle?.cities ?? null}
        calendar={calendar}
        settings={settings}
        nowMs={nowMs}
        headingRef={headingRef}
      />
      {bundle ? (
        <ol aria-label={`Cities in ${nation.name}`} className="flex flex-col gap-8">
          {bundle.cities.map((c) => (
            <li key={c.code}>
              <CityCard
                city={c}
                tripTypes={calendar.trip_types}
                gatewayNote={c.gateway_note === nation.gateway_note ? null : c.gateway_note}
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
