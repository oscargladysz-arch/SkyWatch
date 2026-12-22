/**
 * Nation directory (ARCHITECTURE.md §10.6): search, region, trip type and status filters, and sort
 * orders (pure, tested). The trip of a row is chosen like the arcs of the globe, so the two agree.
 */
import type { GlobeArc, GlobePoint, NationSummary, TripRef, TripType } from '../types/bundles'
import { isDeal } from './deals'
import { type TripFilter, bestTrip, cheapestTrip } from './globeData'

export type StatusFilter = 'all' | 'deals' | 'has-data' | 'warming' | 'no-data'
export type SortKey = 'best-deal' | 'cheapest' | 'alpha' | 'most-trips'

export const STATUS_FILTERS: ReadonlyArray<{ value: StatusFilter; label: string }> = [
  { value: 'all', label: 'All statuses' },
  { value: 'deals', label: 'Deals only' },
  { value: 'has-data', label: 'Has a price' },
  { value: 'warming', label: 'Warming up' },
  { value: 'no-data', label: 'No price' },
]

export const SORT_KEYS: ReadonlyArray<{ value: SortKey; label: string }> = [
  { value: 'best-deal', label: 'Best deal %' },
  { value: 'cheapest', label: 'Cheapest price' },
  { value: 'alpha', label: 'Alphabetical' },
  { value: 'most-trips', label: 'Most trips' },
]

export interface DirectoryQuery {
  search: string
  region: string // 'all' or a region name
  trip: TripFilter
  status: StatusFilter
  sort: SortKey
}

export const DEFAULT_QUERY: DirectoryQuery = { search: '', region: 'all', trip: 'all', status: 'all', sort: 'best-deal' }

/** Lowercase, strip diacritics and punctuation so 'cote' finds "Côte d'Ivoire". */
export function normalizeText(value: string): string {
  return value
    .normalize('NFD')
    .replace(/[̀-ͯ]/g, '')
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, ' ')
    .trim()
}

/** Searchable text per nation: name, ISO2, region, plus the name and code of every city. */
export function buildSearchIndex(nations: readonly NationSummary[], points: readonly GlobePoint[]): Map<string, string> {
  const cityNames = new Map<string, string[]>()
  for (const p of points) {
    const list = cityNames.get(p.iso2) ?? []
    list.push(p.city_name, p.city)
    cityNames.set(p.iso2, list)
  }
  const index = new Map<string, string>()
  for (const n of nations) {
    const parts = [n.name, n.iso2, n.region, ...n.cities, ...(cityNames.get(n.iso2) ?? [])]
    index.set(n.iso2, ` ${normalizeText(parts.join(' '))} `)
  }
  return index
}

/** The trip types each nation's cities are eligible for (GlobePoint.eligible), by ISO2. */
export function eligibleTripsByNation(points: readonly GlobePoint[]): Map<string, Set<TripType>> {
  const eligible = new Map<string, Set<TripType>>()
  for (const p of points) {
    const types = eligible.get(p.iso2) ?? new Set<TripType>()
    for (const t of p.eligible) types.add(t)
    eligible.set(p.iso2, types)
  }
  return eligible
}

/** Every trip with a price, by ISO2: the arcs of the globe. */
export function tripsByNation(arcs: readonly GlobeArc[]): Map<string, TripRef[]> {
  const trips = new Map<string, TripRef[]>()
  for (const a of arcs) {
    const own = trips.get(a.iso2)
    if (own) own.push(a)
    else trips.set(a.iso2, [a])
  }
  return trips
}

/** A nation is listed for a trip type only when one of its cities is eligible for it. */
export function matchesTrip(n: NationSummary, trip: TripFilter, eligible: ReadonlyMap<string, ReadonlySet<TripType>>): boolean {
  return trip === 'all' || (eligible.get(n.iso2)?.has(trip) ?? false)
}

/** Reads the best trip of a nation: it warms up while none of its trips has a deal score. */
function matchesStatus(best: TripRef | null, status: StatusFilter): boolean {
  switch (status) {
    case 'all':
      return true
    case 'deals':
      return isDeal(best)
    case 'has-data':
      return best !== null
    case 'warming':
      return best?.status === 'WARMING_UP'
    case 'no-data':
      return best === null
  }
}

export function matchesSearch(n: NationSummary, search: string, index: Map<string, string>): boolean {
  const q = normalizeText(search)
  if (!q) return true
  const hay = index.get(n.iso2) ?? ` ${normalizeText(`${n.name} ${n.iso2}`)} `
  // Every query word must prefix-match some word ("san mar" -> San Marino).
  return q.split(' ').every((word) => hay.includes(` ${word}`))
}

/** One row: a nation and the trip it shows. */
export interface DirectoryRow {
  nation: NationSummary
  trip: TripRef | null
}

const byName = (a: DirectoryRow, b: DirectoryRow) => a.nation.name.localeCompare(b.nation.name, 'en')

/** Cheaper first; a row without a price after the others. */
function byPrice(a: TripRef | null, b: TripRef | null): number {
  if (a && b) return a.price_usd - b.price_usd
  return a ? -1 : b ? 1 : 0
}

/** Sorts on the trip each row shows; ties are alphabetical. */
function compareRows(sort: SortKey): (a: DirectoryRow, b: DirectoryRow) => number {
  switch (sort) {
    case 'alpha':
      return byName
    case 'most-trips':
      return (a, b) => b.nation.trips_total - a.nation.trips_total || byName(a, b)
    case 'cheapest':
      return (a, b) => byPrice(a.trip, b.trip) || byName(a, b)
    case 'best-deal':
      return (a, b) => {
        const da = a.trip?.scores.drop_pct ?? null
        const db = b.trip?.scores.drop_pct ?? null
        if (da !== null && db !== null) return db - da || byName(a, b)
        if (da !== null) return -1
        if (db !== null) return 1
        // Rows without a deal score follow the others, by price.
        return byPrice(a.trip, b.trip) || byName(a, b)
      }
  }
}

/**
 * The rows of a query, in order. A row shows the best trip of its nation, or its best trip of the chosen type.
 * Sorted by price it shows the cheapest one, but not with "Deals only", where every row has to show a deal.
 */
export function directoryRows(
  nations: readonly NationSummary[],
  trips: ReadonlyMap<string, readonly TripRef[]>,
  query: DirectoryQuery,
  index: Map<string, string>,
  eligible: ReadonlyMap<string, ReadonlySet<TripType>>,
): DirectoryRow[] {
  const showCheapest = query.sort === 'cheapest' && query.status !== 'deals'
  const rows: DirectoryRow[] = []
  for (const nation of nations) {
    if (query.region !== 'all' && nation.region !== query.region) continue
    if (!matchesTrip(nation, query.trip, eligible) || !matchesSearch(nation, query.search, index)) continue
    const own = (trips.get(nation.iso2) ?? []).filter((t) => query.trip === 'all' || t.trip === query.trip)
    const best = bestTrip(own)
    if (matchesStatus(best, query.status)) rows.push({ nation, trip: showCheapest ? cheapestTrip(own) : best })
  }
  return rows.sort(compareRows(query.sort))
}

/** Regions in first-appearance (master) order. */
export function regionsOf(nations: readonly NationSummary[]): string[] {
  const seen: string[] = []
  for (const n of nations) if (!seen.includes(n.region)) seen.push(n.region)
  return seen
}
