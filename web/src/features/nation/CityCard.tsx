import { Crosshair, MapPinned } from 'lucide-react'
import type { CalendarBlock, CityDetail, SummarySettings, TripDetail } from '../../types/bundles'
import { formatKm, formatMinutes } from '../../lib/format'
import { cx } from '../../lib/status'
import { eligibilityLine, tooFarForLines } from '../../lib/tripText'
import { TripRow } from './TripRow'

interface CityCardProps {
  city: CityDetail
  /** All three trip types, switched off or not (calendar.trip_types). */
  tripTypes: CalendarBlock['trip_types']
  settings: Pick<SummarySettings, 'origins' | 'fare_ttl_hours'>
  /** The scrapes it takes to check every trip once (scrapesPerRound). */
  scrapes: number
  nowMs: number
  focused: boolean
  onToggleFocus: (code: string) => void
}

/** One watched city (§10.7): where it is, which trip types it is looked for, and one row per trip. */
export function CityCard({ city, tripTypes, settings, scrapes, nowMs, focused, onToggleFocus }: CityCardProps) {
  const headingId = `city-${city.code}`
  const row = (trip: TripDetail) => {
    // tripTypes holds every trip type (§9.1), so each trip finds the rule of its type.
    const typeInfo = tripTypes.find((t) => t.trip === trip.trip)!
    return <TripRow key={trip.key} trip={trip} cityName={city.name} typeInfo={typeInfo} settings={settings} scrapes={scrapes} nowMs={nowMs} />
  }

  return (
    <article
      aria-labelledby={headingId}
      data-testid={`city-card-${city.code}`}
      data-city={city.code}
      className={cx('scroll-mt-3 rounded-md border bg-panel transition-colors', focused ? 'border-select/70' : 'border-line')}
    >
      <header className="flex flex-wrap items-start gap-x-3 gap-y-2 border-b border-line px-3 py-2.5">
        <div className="min-w-0 flex-1 space-y-0.5">
          <h3 id={headingId} className="text-[0.9375rem] font-bold text-ink">
            {city.name} <span className="num text-2xs font-normal text-ink-3">({city.code})</span>
          </h3>
          <p className="text-2xs text-ink-3">
            Airports: <span className="num">{city.airports.join(', ')}</span>
          </p>
          <p className="text-2xs text-ink-2">
            {formatKm(city.distance_km)} from the nearest home airport · at least about {formatMinutes(city.min_travel_minutes)} each way,
            estimated from the distance
          </p>
          <p className="text-2xs text-ink-2">{eligibilityLine(city.eligible, tripTypes)}</p>
          {tooFarForLines(city.eligible, tripTypes).map((line) => (
            <p key={line} className="text-2xs text-ink-3">
              {line}
            </p>
          ))}
          {city.is_gateway && city.gateway_note && (
            <p className="flex items-start gap-1.5 pt-1 text-2xs text-ink-2">
              <MapPinned aria-hidden className="mt-px size-3.5 shrink-0 text-ink-3" />
              <span>{city.gateway_note}</span>
            </p>
          )}
        </div>
        {/* Below 1280 px the panel lies over the globe, so there the button would change nothing the owner can see. */}
        <button
          type="button"
          aria-pressed={focused}
          onClick={() => onToggleFocus(city.code)}
          title={`Highlight the trips to ${city.name} on the globe`}
          className={cx(
            'hidden h-7 items-center gap-1 rounded border px-2 text-2xs whitespace-nowrap xl:inline-flex',
            focused ? 'border-select/70 text-select' : 'border-line-strong text-ink-2 hover:text-ink',
          )}
        >
          <Crosshair aria-hidden className="size-3.5" />
          Show on globe
        </button>
      </header>

      {city.trips.length === 0 ? (
        <p className="px-3 py-3 text-xs text-ink-3">No trip type this city qualifies for is open right now.</p>
      ) : (
        <ul aria-label={`Trips to ${city.name}`} className="divide-y divide-line/60 px-3">
          {city.trips.map(row)}
        </ul>
      )}
    </article>
  )
}
