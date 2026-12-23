/**
 * One trip of a city (ARCHITECTURE.md §10.7), built like a flight strip: the price on its deal color, what the trip is,
 * then the two flights, the price history and the other dates.
 */
import { ExternalLink, Star } from 'lucide-react'
import type { ReactNode } from 'react'
import type { FareOption, FareView, FlightView, SummarySettings, TripDetail, TripTypeInfo } from '../../types/bundles'
import { Sparkline } from '../../components/Sparkline'
import { Meter, Tag } from '../../components/ui'
import { TIER_LABELS } from '../../lib/colors'
import { SOURCE_LABELS, SOURCE_TITLES, tripColor, warmupDays, warmupTitle } from '../../lib/deals'
import {
  formatAge,
  formatCalendarDay,
  formatClock,
  formatDates,
  formatDayOffset,
  formatPriceDelta,
  formatPriceDeltaPrecise,
  formatTrip,
  formatUsd,
  formatUtc,
  plural,
} from '../../lib/format'
import { cx } from '../../lib/status'
import { bagsText, cheapestOfText, compareTitle, legText, maxStopsText, noDataText } from '../../lib/tripText'

const DATES_TITLE = 'The day you leave home and the day you are back home.'
const SELF_TRANSFER_TITLE =
  'On the way you may have to collect your bags, change the airport and check in again. If you miss a flight, the next one does not wait for you.'

interface TripRowProps {
  trip: TripDetail
  /** The city of the trip, for the label of the price history. */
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

/** The price and what it is worth: on the deal color with a deal score, on foam while the trip warms up. */
function PriceBlock({ trip }: { trip: TripDetail }) {
  const { fare, scores, status } = trip
  const box = 'order-first flex w-32 shrink-0 flex-col justify-center gap-0.5 px-3 py-2.5 text-xs'
  if (fare === null) return <p className={cx(box, 'bg-cloud text-sm font-bold')}>No price</p>
  const price = <b className="text-2xl">{formatUsd(fare.price_usd)}</b>
  if (status === 'VERIFIED' && scores.drop_pct !== null && scores.tier !== null) {
    return (
      <p className={box} style={{ backgroundColor: tripColor(trip) }} title={formatPriceDeltaPrecise(scores.drop_pct, trip.baseline?.median ?? null)}>
        {price}
        <b>{formatPriceDelta(scores.drop_pct)}</b>
        <span>{TIER_LABELS[scores.tier]}</span>
      </p>
    )
  }
  const { done, text } = warmupDays(trip.sample_days, trip.required_days)
  return (
    <p className={cx(box, 'bg-foam')} title={warmupTitle(trip.required_days)}>
      {price}
      <b>Warming up</b>
      <span className="mb-0.5">{text}</span>
      <Meter done={done} required={trip.required_days} />
    </p>
  )
}

/** One direction: its times and airports on a line with a ring per stop, and how the flight goes. */
function Flight({ direction, flight }: { direction: 'Out' | 'Back'; flight: FlightView }) {
  const { departs, arrives, from, to, stops } = flight
  return (
    <li>
      <span className="flex items-center gap-2 whitespace-nowrap">
        <span>
          {formatClock(departs)} <b>{from}</b>
        </span>
        <span className="sr-only"> to </span>
        <span aria-hidden className="relative h-3 min-w-6 flex-1">
          <span className="absolute inset-x-0 top-[5px] h-[1.5px] bg-ink" />
          {stops.map((stop, i) => (
            <span
              key={stop}
              data-part="stop"
              className="absolute top-0.5 size-2 -translate-x-1/2 rounded-full border-[1.5px] border-ink bg-hull"
              style={{ left: `${((i + 1) * 100) / (stops.length + 1)}%` }}
            />
          ))}
        </span>
        <span>
          <b>{to}</b> {formatClock(arrives)}
          {formatDayOffset(departs, arrives)}
        </span>
      </span>
      <span className="block text-xs text-ink-2">{legText(direction, flight)}</span>
    </li>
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

/** The flights of the current price, what it includes and how old it is. */
function Flights({ fare, trip, nowMs }: { fare: FareView; trip: TripDetail; nowMs: number }) {
  const live = fare.source === 'kiwi'
  return (
    <>
      <ul aria-label="Flights" className="flex flex-col gap-3">
        <Flight direction="Out" flight={fare.outbound} />
        <Flight direction="Back" flight={fare.inbound} />
      </ul>
      <p className="text-xs text-ink-2">
        {fare.bags && <span>{`${bagsText(fare.bags)}.`}</span>}
        {fare.bags && ' '}
        <span title={formatUtc(fare.observed_at)}>{`Checked ${formatAge(fare.observed_at, nowMs)}.`}</span>
      </p>
      {(!live || trip.self_transfer) && (
        <p className="flex flex-wrap gap-2">
          {!live && <Tag title={SOURCE_TITLES[fare.source]}>{SOURCE_LABELS[fare.source]}</Tag>}
          {trip.self_transfer && <Tag title={SELF_TRANSFER_TITLE}>Self-transfer possible</Tag>}
        </p>
      )}
    </>
  )
}

function OtherDates({ options }: { options: readonly FareOption[] }) {
  return (
    <div className="text-xs">
      <p className="mb-0.5 font-bold">Other dates</p>
      <ul aria-label="Other dates" className="flex flex-col gap-0.5">
        {options.map((a) => (
          <li key={a.depart_date} title={fullDates(a.depart_date, a.return_date)}>
            {a.booking_link === null ? (
              <b>{formatUsd(a.price_usd)}</b>
            ) : (
              <NewTabLink href={a.booking_link} name={`${formatUsd(a.price_usd)}, open the booking page at Kiwi.com`} className="link font-bold">
                {formatUsd(a.price_usd)}
              </NewTabLink>
            )}
            {` ${formatDates(a.depart_date, a.return_date)}, ${a.origin}, ${maxStopsText(a.stops)}`}
          </li>
        ))}
      </ul>
    </div>
  )
}

export function TripRow({ trip, cityName, typeInfo, settings, scrapes, nowMs }: TripRowProps) {
  const { fare, baseline, alternatives } = trip
  // The history needs two days with a price. Before that a trip shows its usual price alone, and a priced trip without
  // one says that it has no history yet.
  const pricedDays = trip.sparkline?.values.filter((v) => v !== null).length ?? 0
  const showSparkline = pricedDays > 1 || (fare !== null && baseline === null)
  const showHistory = baseline !== null || showSparkline

  return (
    <li data-testid={`trip-row-${trip.key}`} className="overflow-hidden rounded-md border border-line bg-hull">
      <div className="flex">
        <div className="flex min-w-0 flex-1 flex-col justify-center gap-0.5 px-3 py-2.5">
          <div className="flex flex-wrap items-center justify-between gap-x-2">
            <h4 className="font-bold">{trip.label}</h4>
            {fare && trip.is_best && (
              <span className="inline-flex items-center gap-1 text-xs font-bold whitespace-nowrap">
                <Star aria-hidden className="size-3 fill-current" />
                {trip.status === 'VERIFIED' ? 'Best deal' : 'Lowest price'}
              </span>
            )}
          </div>
          {fare ? (
            <>
              <p title={`${DATES_TITLE} ${fullDates(fare.depart_date, fare.return_date)}`}>{formatTrip(fare.depart_date, fare.return_date, fare.days)}</p>
              <p className="text-xs text-ink-2">{`from ${fare.outbound.from}, ${cheapestOfText(settings.origins.length)}`}</p>
            </>
          ) : (
            <>
              <p className="text-xs">{noDataText(trip, typeInfo, settings, scrapes)}</p>
              {trip.checked_at !== null && (
                <p className="text-xs text-ink-2" title={formatUtc(trip.checked_at)}>
                  {`Last answer ${formatAge(trip.checked_at, nowMs)}`}
                </p>
              )}
            </>
          )}
        </div>
        <PriceBlock trip={trip} />
      </div>

      {(fare || showHistory) && (
        <div className="flex flex-col gap-3 border-t border-line p-3">
          {fare && <Flights fare={fare} trip={trip} nowMs={nowMs} />}
          {(showHistory || alternatives.length > 0) && (
            <div className="grid gap-x-5 gap-y-3 sm:grid-cols-[10.75rem_minmax(0,1fr)]">
              {showHistory && (
                <div className={cx('flex flex-col gap-1', alternatives.length === 0 && 'sm:col-span-2')}>
                  {showSparkline && (
                    <Sparkline
                      data={trip.sparkline}
                      median={baseline?.median ?? null}
                      current={fare?.price_usd ?? null}
                      subject={`${trip.label} in ${cityName}`}
                    />
                  )}
                  {baseline && (
                    <p className="text-xs text-ink-2">{`Usually ${formatUsd(baseline.median)} (median of ${plural(trip.sample_days, 'day')})`}</p>
                  )}
                </div>
              )}
              {alternatives.length > 0 && <OtherDates options={alternatives} />}
            </div>
          )}
          {fare && (
            <p className="flex flex-wrap gap-2">
              {fare.booking_link !== null && (
                <NewTabLink href={fare.booking_link} name="Open the booking page at Kiwi.com" className="btn btn-sm btn-primary">
                  Kiwi.com
                  <ExternalLink aria-hidden className="size-3" />
                </NewTabLink>
              )}
              <NewTabLink href={fare.google_flights_link} name="Open Google Flights for these dates" title={compareTitle(typeInfo)} className="btn btn-sm">
                Google Flights
                <ExternalLink aria-hidden className="size-3" />
              </NewTabLink>
            </p>
          )}
        </div>
      )}
    </li>
  )
}
