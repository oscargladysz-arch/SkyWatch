/**
 * What the deal globe draws (ARCHITECTURE.md §10.5; pure, tested). Every arc starts at summary.home.
 *  - "All trips": the arc of each city's best trip (is_city_best).
 *  - A trip type: per city, its best trip of that type (§7.6).
 *  - The deal slider above 0 keeps only VERIFIED arcs at least that many percent below their usual price.
 */
import type { GlobeArc, GlobePoint, LatLon, TripRef, TripType } from '../types/bundles'
import { NO_DATA_COLOR, withAlpha } from './colors'
import { type ColorMode, tripColor } from './deals'
import { formatUsd } from './format'

/** The trip-type filter of the globe and the directory: all trips, or one trip type. */
export type TripFilter = 'all' | TripType

const TRIP_FILTERS: readonly unknown[] = ['all', 'long_weekend', 'break_8', 'break_11']

/** True for a valid stored filter value (skywatch.globe.trip); anything else means 'all'. */
export function isTripFilter(value: unknown): value is TripFilter {
  return TRIP_FILTERS.includes(value)
}

export interface ArcQuery {
  trip: TripFilter
  /** Minimum drop % (0 = all prices). */
  minDrop: number
}

/** The cheapest trip (§7.6); ties keep the first. */
export function cheapestTrip<T extends TripRef>(trips: readonly T[]): T | null {
  let best: T | null = null
  for (const t of trips) if (best === null || t.price_usd < best.price_usd) best = t
  return best
}

/** The best trip (§7.6): the VERIFIED trip with the highest deal score, else the cheapest; ties keep the first. */
export function bestTrip<T extends TripRef>(trips: readonly T[]): T | null {
  let best: T | null = null
  for (const t of trips) {
    if (t.status !== 'VERIFIED') continue
    if (best === null || (t.scores.deal_score ?? 0) > (best.scores.deal_score ?? 0)) best = t
  }
  return best ?? cheapestTrip(trips)
}

function passesDealFilter(arc: GlobeArc, minDrop: number): boolean {
  return arc.status === 'VERIFIED' && arc.scores.drop_pct !== null && arc.scores.drop_pct >= minDrop
}

/** The arcs to draw, in array order (catalog order). */
export function selectArcs(arcs: readonly GlobeArc[], q: ArcQuery): GlobeArc[] {
  let chosen: GlobeArc[]
  if (q.trip === 'all') {
    chosen = arcs.filter((a) => a.is_city_best)
  } else {
    chosen = []
    for (const cityArcs of arcsByCity(arcs.filter((a) => a.trip === q.trip)).values()) {
      const best = bestTrip(cityArcs)
      if (best !== null) chosen.push(best)
    }
  }
  return q.minDrop > 0 ? chosen.filter((a) => passesDealFilter(a, q.minDrop)) : chosen
}

/** Arcs grouped by city code, in array order. */
export function arcsByCity(arcs: readonly GlobeArc[]): Map<string, GlobeArc[]> {
  const m = new Map<string, GlobeArc[]>()
  for (const a of arcs) {
    const list = m.get(a.city)
    if (list) list.push(a)
    else m.set(a.city, [a])
  }
  return m
}

/** priced: the point has a trip to show; no-price: eligible, no price; not-eligible: too far for the filtered type. */
export type PointKind = 'priced' | 'no-price' | 'not-eligible'

export interface PointView {
  color: string
  kind: PointKind
  /** The trip the point stands for: the city's best trip ("All trips") or its arc of the filtered type. */
  trip: TripRef | null
}

/**
 * How a city point is drawn (§10.5). "All trips" follows the city's best trip; with a trip type the
 * point follows the city's arc of that type, is slate without one and not-eligible when the city lacks the type.
 */
export function pointView(
  point: GlobePoint,
  cityArcs: readonly GlobeArc[] | undefined,
  filter: TripFilter,
  mode: ColorMode,
): PointView {
  if (filter !== 'all' && !point.eligible.includes(filter)) {
    return { color: NO_DATA_COLOR, kind: 'not-eligible', trip: null }
  }
  const trip = filter === 'all' ? point.best : bestTrip((cityArcs ?? []).filter((a) => a.trip === filter))
  if (trip === null) return { color: NO_DATA_COLOR, kind: 'no-price', trip: null }
  return { color: tripColor(trip, mode), kind: 'priced', trip }
}

/** A city the map names: "Lisbon $540", or only "Lisbon" when it has no price. */
export interface CityName extends LatLon {
  city: string
  text: string
}

/** The cities the map names: the selected one, else those of the open nation, else those of the best deals, the best first. */
export function namedCities(
  points: readonly GlobePoint[],
  pointViews: ReadonlyMap<string, PointView>,
  { selectedNation, selectedCity, topCities }: { selectedNation: string | null; selectedCity: string | null; topCities: readonly string[] },
): CityName[] {
  const open = points.filter((p) => (selectedCity !== null ? p.city === selectedCity : p.iso2 === selectedNation))
  const shown = open.length > 0 ? open : topCities.flatMap((c) => points.find((p) => p.city === c) ?? [])
  return shown.map(({ city, city_name, lat, lon }) => {
    const trip = pointViews.get(city)?.trip
    return { city, lat, lon, text: trip ? `${city_name} ${formatUsd(trip.price_usd)}` : city_name }
  })
}

/**
 * Arc stroke colors from home to the city: faint at home, where every arc starts (otherwise the start
 * would be one bright blob), and full strength at the city.
 */
export function arcGradient(
  arc: Pick<GlobeArc, 'status' | 'scores'>,
  mode: ColorMode,
  emphasis: 'normal' | 'focus' | 'dim',
): [string, string] {
  const base = tripColor(arc, mode)
  if (emphasis === 'dim') return [withAlpha(base, 0.02), withAlpha(base, 0.1)]
  if (emphasis === 'focus') return [withAlpha(base, 0.6), withAlpha(base, 1)]
  const muted = arc.status === 'WARMING_UP' && mode === 'deal'
  return muted ? [withAlpha(base, 0.04), withAlpha(base, 0.32)] : [withAlpha(base, 0.08), withAlpha(base, 0.78)]
}
