/**
 * One trip of a city in the nation drill-down (ARCHITECTURE.md §10.7). Its parts stand below each other in the order
 * of the markup; src/index.css places them side by side in a wide panel: `.trip-label` (label, badge and pill),
 * `.trip-price`, `.trip-dates`, `.trip-flights`, `.trip-bags`, `.trip-age`, `.trip-links`, `.trip-history` (usual
 * price and sparkline) and `.trip-other` (other dates). A trip without a price has `.trip-reason` in place of the
 * lines from the price to the links.
 */
import { ExternalLink, Star } from 'lucide-react'
import type { ReactNode } from 'react'
import type { FareView, FlightView, SummarySettings, TripDetail, TripTypeInfo } from '../../types/bundles'
import { Sparkline } from '../../components/Sparkline'
import { DeltaPill, NoDataPill, Tag, WarmingPill } from '../../components/ui'
import { TIER_LABELS } from '../../lib/colors'
import { SOURCE_LABELS, SOURCE_TITLES, tripColor, warmupText, warmupTitle } from '../../lib/deals'
import { formatAge, formatCalendarDay, formatDateRange, formatTrip, formatUsd, formatUtc, plural } from '../../lib/format'
import { cx } from '../../lib/status'
import { bagsText, cheapestOfText, compareTitle, flightDetailsText, flightTimesText, maxStopsText, noDataText } from '../../lib/tripText'

const DATES_TITLE = 'The day you leave home and the day you are back home.'
const SELF_TRANSFER_TITLE =
  'On the way you may have to collect your bags, change the airport and check in again. If you miss a flight, the next one does not wait for you.'

const LINK_BUTTON =
  'inline-flex h-7 items-center gap-1 rounded border border-line-strong px-2 text-2xs whitespace-nowrap hover:border-select hover:text-select'

interface TripRowProps {
  trip: TripDetail
  /** The city of the trip, for the label of the sparkline. */
  cityName: string
  /** The rule of the trip's type, for its travel-time limits. */
  typeInfo: TripTypeInfo
  settings: Pick<SummarySettings, 'origins' | 'fare_ttl_hours'>
  /** The scrapes it takes to check every trip once (scrapesPerRound). */
  scrapes: number
  nowMs: number
}

/** 'Thu Jun 3, 2027 to Sun Jun 6, 2027': the dates with their year, for a title. */
function fullDates(depart: string, ret: string): string {
  return `${formatCalendarDay(depart)} to ${formatCalendarDay(ret)}`
}

/** The deal pill and the tier label of a VERIFIED trip, the warming pill, or "No price". */
function StatusPill({ trip, color }: { trip: TripDetail; color: string }) {
  const { drop_pct: dropPct, tier } = trip.scores
  if (trip.status === 'VERIFIED' && dropPct !== null && tier !== null) {
    return (
      <>
        <DeltaPill dropPct={dropPct} color={color} usual={trip.baseline?.median ?? null} />
        <span className="text-2xs font-bold" style={{ color }}>
          {TIER_LABELS[tier]}
        </span>
      </>
    )
  }
  if (trip.status === 'WARMING_UP') {
    return <WarmingPill title={warmupTitle(trip.required_days)}>{warmupText(trip.sample_days, trip.required_days)}</WarmingPill>
  }
  return <NoDataPill />
}

/** One direction: when and between which airports, in a line that never breaks, and how. */
function Flight({ name, flight }: { name: string; flight: FlightView }) {
  return (
    <div className="grid grid-cols-[2rem_minmax(0,1fr)]">
      <dt className="text-ink-3">{name}</dt>
      <dd className="num whitespace-nowrap text-ink-2">{flightTimesText(flight)}</dd>
      <dd className="col-start-2 text-ink-3">{flightDetailsText(flight)}</dd>
    </div>
  )
}

/** A link that opens in a new tab; `name` says where it leads. */
function NewTabLink({ href, name, title, className, children }: { href: string; name: string; title?: string; className: string; children: ReactNode }) {
  return (
    <a href={href} target="_blank" rel="noopener noreferrer" aria-label={`${name} (opens in a new tab)`} title={title} className={className}>
      {children}
    </a>
  )
}

/** The current price with its dates, flights, bags, age and links. */
function Fare({ fare, trip, typeInfo, settings, nowMs }: { fare: FareView } & Pick<TripRowProps, 'trip' | 'typeInfo' | 'settings' | 'nowMs'>) {
  return (
    <>
      <p className="trip-price flex flex-wrap items-baseline gap-x-2">
        <span className="num text-[0.9375rem] font-bold text-ink">{formatUsd(fare.price_usd)}</span>
        <span className="text-2xs text-ink-3">
          from {fare.outbound.from}, {cheapestOfText(settings.origins.length)}
        </span>
      </p>
      <p className="trip-dates num text-2xs text-ink-2" title={`${DATES_TITLE} ${fullDates(fare.depart_date, fare.return_date)}`}>
        {formatTrip(fare.depart_date, fare.return_date, fare.days)}
      </p>
      <dl className="trip-flights space-y-1 text-2xs">
        <Flight name="Out" flight={fare.outbound} />
        <Flight name="Back" flight={fare.inbound} />
      </dl>
      {fare.bags && <p className="trip-bags text-2xs text-ink-3">{bagsText(fare.bags)}</p>}
      <p className="trip-age flex flex-wrap items-center gap-1.5 text-2xs text-ink-3">
        <span title={formatUtc(fare.observed_at)}>Checked {formatAge(fare.observed_at, nowMs)}</span>
        {fare.source !== 'kiwi' && <Tag title={SOURCE_TITLES[fare.source]}>{SOURCE_LABELS[fare.source]}</Tag>}
        {trip.self_transfer && <Tag title={SELF_TRANSFER_TITLE}>Self-transfer possible</Tag>}
      </p>
      <p className="trip-links flex flex-wrap gap-2">
        {fare.booking_link !== null && (
          <NewTabLink href={fare.booking_link} name="Open the booking page at Kiwi.com" className={cx(LINK_BUTTON, 'font-bold text-ink')}>
            Kiwi.com
            <ExternalLink aria-hidden className="size-3" />
          </NewTabLink>
        )}
        <NewTabLink
          href={fare.google_flights_link}
          name="Open Google Flights for these dates"
          title={compareTitle(typeInfo)}
          className={cx(LINK_BUTTON, 'text-ink-2')}
        >
          Google Flights
          <ExternalLink aria-hidden className="size-3" />
        </NewTabLink>
      </p>
    </>
  )
}

export function TripRow({ trip, cityName, typeInfo, settings, scrapes, nowMs }: TripRowProps) {
  const { fare, baseline } = trip
  const color = tripColor(trip)
  // A sparkline needs two days with a price. Before that a trip shows its usual price alone, and a priced trip without
  // one says that it has no history yet.
  const pricedDays = trip.sparkline?.values.filter((v) => v !== null).length ?? 0
  const showSparkline = pricedDays > 1 || (fare !== null && baseline === null)

  return (
    <li data-testid={`trip-row-${trip.key}`} className="trip-row py-2.5">
      <div className="trip-label flex flex-wrap items-center gap-x-2 gap-y-1">
        <h4 className="text-xs font-bold text-ink">{trip.label}</h4>
        {fare && trip.is_best && (
          <span className="inline-flex items-center gap-0.5 text-2xs font-bold" style={{ color }}>
            <Star aria-hidden className="size-3 fill-current" />
            {trip.status === 'VERIFIED' ? 'Best deal' : 'Lowest price'}
          </span>
        )}
        <StatusPill trip={trip} color={color} />
      </div>

      {fare ? (
        <Fare fare={fare} trip={trip} typeInfo={typeInfo} settings={settings} nowMs={nowMs} />
      ) : (
        <div className="trip-reason space-y-0.5 text-2xs">
          <p className="text-ink-2">{noDataText(trip, typeInfo, settings, scrapes)}</p>
          {trip.checked_at !== null && (
            <p className="text-ink-3" title={formatUtc(trip.checked_at)}>
              Last answer {formatAge(trip.checked_at, nowMs)}
            </p>
          )}
        </div>
      )}

      {(baseline || showSparkline) && (
        <div className="trip-history space-y-1 text-2xs text-ink-2">
          {baseline && (
            <p>
              Usually {formatUsd(baseline.median)} (median of {plural(trip.sample_days, 'day')})
            </p>
          )}
          {showSparkline && (
            <Sparkline
              data={trip.sparkline}
              median={baseline?.median ?? null}
              current={fare?.price_usd ?? null}
              color={color}
              subject={`${trip.label} in ${cityName}`}
            />
          )}
        </div>
      )}

      {trip.alternatives.length > 0 && (
        <div className="trip-other text-2xs">
          <p className="font-bold text-ink-3">Other dates</p>
          <ul className="num space-y-0.5 text-ink-2">
            {trip.alternatives.map((a) => (
              <li key={a.depart_date} title={fullDates(a.depart_date, a.return_date)}>
                {a.booking_link === null ? (
                  formatUsd(a.price_usd)
                ) : (
                  <NewTabLink
                    href={a.booking_link}
                    name={`${formatUsd(a.price_usd)}, open the booking page at Kiwi.com`}
                    className="text-ink underline decoration-line-strong underline-offset-2 hover:text-select"
                  >
                    {formatUsd(a.price_usd)}
                  </NewTabLink>
                )}{' '}
                · {formatDateRange(a.depart_date, a.return_date)} ·{' '}
                <span className="font-sans whitespace-nowrap">
                  from {a.origin} · {maxStopsText(a.stops)}
                </span>
              </li>
            ))}
          </ul>
        </div>
      )}
    </li>
  )
}
