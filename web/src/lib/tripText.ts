/**
 * The texts about trips (ARCHITECTURE.md §10.2, §10.7, §10.8): flights, stops and bags, travel-time limits, reasons
 * without a price, eligibility and the best price per trip type. Trip labels come from the bundles, never from this file.
 */
import type {
  Bags,
  CityDetail,
  FlightView,
  NationSummary,
  SummarySettings,
  TripDetail,
  TripRef,
  TripType,
  TripTypeInfo,
  Weekday,
} from '../types/bundles'
import { formatAgeShort, formatDates, formatDay, formatDuration, formatKm, formatMinutes, numberWord, plural } from './format'

const WEEKDAY_NAMES: readonly Weekday[] = ['MON', 'TUE', 'WED', 'THU', 'FRI', 'SAT', 'SUN']
const WEEKDAY_WORDS: Readonly<Record<Weekday, string>> = {
  MON: 'Monday',
  TUE: 'Tuesday',
  WED: 'Wednesday',
  THU: 'Thursday',
  FRI: 'Friday',
  SAT: 'Saturday',
  SUN: 'Sunday',
}

/** The travel-time limits of the two directions of a trip type; both are null when it has none. */
type Limits = Pick<TripTypeInfo, 'max_travel_minutes' | 'return_max_travel_minutes'>

/** 'a', 'a and b', 'a, b and c' */
export function listText(items: readonly string[]): string {
  return items.length < 2 ? items.join('') : `${items.slice(0, -1).join(', ')} and ${items[items.length - 1]}`
}

/** 'six home airports', 'one home airport': the count of settings.origins written as a word (§10.2). */
export function homeAirportsText(originCount: number): string {
  return `${numberWord(originCount)} ${originCount === 1 ? 'home airport' : 'home airports'}`
}

/** 'cheapest of your six home airports', the meaning of every price (§10.2); the count is settings.origins.length. */
export function cheapestOfText(originCount: number): string {
  return `cheapest of your ${homeAirportsText(originCount)}`
}

/** The stops of one flight: 'nonstop', '1 stop (DUB)', '2 stops (LAX, NAN)'. */
function stopsText(stops: readonly string[]): string {
  return stops.length === 0 ? 'nonstop' : `${plural(stops.length, 'stop')} (${stops.join(', ')})`
}

/** The stops of a TripRef or a FareOption, the larger number of its two directions: 'nonstop', 'up to 1 stop'. */
export function maxStopsText(stops: number): string {
  return stops === 0 ? 'nonstop' : `up to ${plural(stops, 'stop')}`
}

/** The line under a flight: 'Out Thu Jun 3, 5 h 45 min, nonstop, Icelandair', without the airlines when the source does not name them. */
export function legText(direction: 'Out' | 'Back', { departs, minutes, stops, airlines }: FlightView): string {
  return [`${direction} ${formatDay(departs)}`, formatMinutes(minutes), stopsText(stops), listText(airlines)].filter(Boolean).join(', ')
}

/** 'Personal item, cabin bag and 2 checked bags included' or 'No bags included'. */
export function bagsText({ personal_item: personal, cabin_bag: cabin, checked_bag: checked }: Bags): string {
  const counts: [number, string][] = [[personal, 'personal item'], [cabin, 'cabin bag'], [checked, 'checked bag']]
  const included = listText(counts.filter(([n]) => n > 0).map(([n, bag]) => (n === 1 ? bag : plural(n, bag))))
  return `${included ? included.charAt(0).toUpperCase() + included.slice(1) : 'No bags'} included`
}

/** 'the limits of 6 h out and 6 h 45 min back', 'the limit of 24 h each way', or null for a trip type without a limit. */
function limitsText({ max_travel_minutes: out, return_max_travel_minutes: back }: Limits): string | null {
  if (out === null || back === null) return null
  if (out === back) return `the limit of ${formatMinutes(out)} each way`
  return `the limits of ${formatMinutes(out)} out and ${formatMinutes(back)} back`
}

/** The title of the Google Flights link: it holds dates and airports only, so the page can list flights that do not fit. */
export function compareTitle(limits: Limits): string {
  const text = limitsText(limits)
  const example = text === null ? '' : `, for example above ${text}`
  return `Compare these dates at Google Flights. It may list flights that SkyWatch leaves out${example}.`
}

/** The reason a trip has no price (§10.7); null for a trip with a price. `scrapes` is scrapesPerRound. */
export function noDataText(
  trip: Pick<TripDetail, 'no_data_reason' | 'self_transfer'>,
  limits: Limits,
  settings: Pick<SummarySettings, 'fare_ttl_hours'>,
  scrapes: number,
): string | null {
  switch (trip.no_data_reason) {
    case null:
      return null
    case 'no_itinerary': {
      const limit = limitsText(limits)
      const rules = ['the dates', 'your departure hours', 'the home area', ...(limit === null ? [] : [limit])]
      const evenWith = trip.self_transfer ? ', even with a self-transfer' : ''
      return `The last answer from Kiwi.com had no trip that fits ${listText(rules)}${evenWith}.`
    }
    case 'lookup_failed':
      return 'The last check of this trip failed. SkyWatch tries again in one of the next scrapes.'
    case 'stale':
      return `The last check of this trip is more than ${formatDuration(settings.fare_ttl_hours)} old, or its dates have passed, so its result no longer counts.`
    case 'not_checked':
      return `Not checked yet. SkyWatch gets to every trip within about ${plural(scrapes, 'scrape')}.`
  }
}

/** 'At most 6 h of travel each way (6 h 45 min on the way back), layovers included.' or 'No travel-time limit.' */
export function limitText({ max_travel_minutes: out, return_max_travel_minutes: back }: Limits): string {
  if (out === null || back === null) return 'No travel-time limit.'
  const wayBack = out === back ? '' : ` (${formatMinutes(back)} on the way back)`
  return `At most ${formatMinutes(out)} of travel each way${wayBack}, layovers included.`
}

/**
 * The rule of a trip type on the "What SkyWatch looks for" page (§10.8), under its label: 'Leave on a Thursday, come back
 * on Sunday: 4 days.', '8 to 10 days inside a break.' or 'Switched off.'
 */
export function tripTypeText(typeInfo: TripTypeInfo): string {
  const { days_min: daysMin, days_max: daysMax } = typeInfo
  if (!typeInfo.enabled) return 'Switched off.'
  if (typeInfo.depart_weekday !== null) {
    const back = WEEKDAY_NAMES[(WEEKDAY_NAMES.indexOf(typeInfo.depart_weekday) + daysMin - 1) % 7]
    return `Leave on a ${WEEKDAY_WORDS[typeInfo.depart_weekday]}, come back on ${WEEKDAY_WORDS[back]}: ${plural(daysMin, 'day')}.`
  }
  return `${daysMin === daysMax ? '' : `${daysMin} to `}${plural(daysMax, 'day')} inside a break.`
}

/** '2,267 km from home, about 2 h 55 min each way at best.': the shortest time the distance allows, not a flight. */
export function distanceText(city: Pick<CityDetail, 'distance_km' | 'min_travel_minutes'>): string {
  return `${formatKm(city.distance_km)} from home, about ${formatMinutes(city.min_travel_minutes)} each way at best.`
}

/** 'Close enough for every trip type.' or 'Looked for: Break, 11+ days. Too far for: Long weekend and Break, 8+ days.' */
export function reachText(eligible: readonly TripType[], tripTypes: readonly TripTypeInfo[]): string {
  const near = tripTypes.filter((t) => eligible.includes(t.trip)).map((t) => t.label)
  const far = tripTypes.filter((t) => t.enabled && t.max_travel_minutes !== null && !eligible.includes(t.trip)).map((t) => t.label)
  if (far.length === 0) return 'Close enough for every trip type.'
  if (near.length === 0) return 'Too far for every trip type.'
  return `Looked for: ${listText(near)}. Too far for: ${listText(far)}.`
}

/** 'Caribbean, Americas. 2 of 5 trips have a price, 1 has a deal score.' */
export function nationText(
  n: Pick<NationSummary, 'region' | 'continent' | 'trips_total' | 'trips_with_fares' | 'trips_verified'>,
): string {
  const where = n.region === n.continent ? n.region : `${n.region}, ${n.continent}`
  const trips = plural(n.trips_total, 'trip')
  if (n.trips_with_fares === 0) return `${where}. None of ${trips} has a price.`
  const have = (count: number) => (count === 1 ? 'has' : 'have')
  const scored = n.trips_verified === 0 ? 'none has' : `${n.trips_verified} ${have(n.trips_verified)}`
  return `${where}. ${n.trips_with_fares} of ${trips} ${have(n.trips_with_fares)} a price, ${scored} a deal score.`
}

/** The label of a trip after the name of a city: 'Spring break, 11+ days' becomes 'spring break 11+ days'. */
export function listLabel(label: string): string {
  return label.charAt(0).toLowerCase() + label.slice(1).replace(', ', ' ')
}

/** One trip type under "Best price per trip type" in the nation header (§10.7). */
export type ByTripRow =
  | { kind: 'priced'; trip: TripRef; detail: string }
  | { kind: 'no-price'; trip: null; detail: null }
  | { kind: 'too-far'; trip: null; detail: string }

/** The cheapest trip of the type (ref, from nation.by_trip), no-price while a city is eligible, else too-far. */
export function byTripRow(
  typeInfo: TripTypeInfo,
  ref: TripRef | null,
  cities: readonly Pick<CityDetail, 'eligible' | 'min_travel_minutes'>[],
  nowMs: number,
): ByTripRow {
  if (ref !== null) {
    return { kind: 'priced', trip: ref, detail: `${formatDates(ref.depart_date, ref.return_date)}, ${formatAgeShort(ref.observed_at, nowMs)}` }
  }
  if (cities.some((c) => c.eligible.includes(typeInfo.trip))) return { kind: 'no-price', trip: null, detail: null }
  const least = formatMinutes(Math.min(...cities.map((c) => c.min_travel_minutes)))
  return { kind: 'too-far', trip: null, detail: `Too far, about ${least} each way` }
}
