import type { CalendarBlock, CityDetail, SummarySettings, TripDetail } from '../../types/bundles'
import { Note } from '../../components/ui'
import { cx } from '../../lib/status'
import { distanceText, listText, reachText } from '../../lib/tripText'
import { TripRow } from './TripRow'

interface CityCardProps {
  city: CityDetail
  /** All three trip types, switched off or not (calendar.trip_types). */
  tripTypes: CalendarBlock['trip_types']
  /** The gateway note of the city when the nation does not already show it. */
  gatewayNote: string | null
  settings: Pick<SummarySettings, 'origins' | 'fare_ttl_hours'>
  /** The scrapes it takes to check every trip once (scrapesPerRound). */
  scrapes: number
  nowMs: number
  focused: boolean
  onToggleFocus: (code: string) => void
}

/** 'REK, airports KEF and RKV', or 'KIN' when the only airport has the code of the city. */
function codesText({ code, airports }: CityDetail): string {
  if (airports.length === 1 && airports[0] === code) return code
  return `${code}, ${airports.length === 1 ? 'airport' : 'airports'} ${listText(airports)}`
}

/** One watched city (§10.7): where it is, which trip types it is looked for, and one strip per trip. */
export function CityCard({ city, tripTypes, gatewayNote, settings, scrapes, nowMs, focused, onToggleFocus }: CityCardProps) {
  const headingId = `city-${city.code}`
  const row = (trip: TripDetail) => {
    // tripTypes holds every trip type (§9.1), so each trip finds the rule of its type.
    const typeInfo = tripTypes.find((t) => t.trip === trip.trip)!
    return <TripRow key={trip.key} trip={trip} cityName={city.name} typeInfo={typeInfo} settings={settings} scrapes={scrapes} nowMs={nowMs} />
  }

  return (
    <article aria-labelledby={headingId} data-testid={`city-card-${city.code}`} data-city={city.code} className="flex scroll-mt-4 flex-col gap-4">
      <header className="flex flex-col gap-1">
        <div className="flex items-center justify-between gap-3">
          <div className="flex min-w-0 flex-wrap items-baseline gap-x-2">
            <h3 id={headingId} className="text-2xl font-bold">
              {city.name}
            </h3>
            <span className="text-ink-2">{codesText(city)}</span>
          </div>
          {/* Below 1280 px the nation lies over the map, so there the button would change nothing the owner can see. */}
          <button
            type="button"
            aria-pressed={focused}
            onClick={() => onToggleFocus(city.code)}
            title={`Highlight the trips to ${city.name} on the map`}
            className={cx('btn btn-sm hidden xl:inline-flex', focused && 'btn-primary')}
          >
            Show on map
          </button>
        </div>
        <p className="text-xs text-ink-2">{distanceText(city)}</p>
        <p className="text-xs text-ink-2">{reachText(city.eligible, tripTypes)}</p>
        {gatewayNote !== null && <Note lead="Gateway">{gatewayNote}</Note>}
      </header>
      {city.trips.length === 0 ? (
        <p>No trip type this city qualifies for is open right now.</p>
      ) : (
        <ul aria-label={`Trips to ${city.name}`} className="flex flex-col gap-2.5">
          {city.trips.map(row)}
        </ul>
      )}
    </article>
  )
}
