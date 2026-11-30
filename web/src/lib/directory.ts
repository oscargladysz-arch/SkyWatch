/** 167-nation directory: search, region + status filters and sort orders (pure, tested). */
import type { GlobePoint, NationSummary } from '../types/bundles'
import { isDeal } from './deals'

export type StatusFilter = 'all' | 'deals' | 'has-data' | 'warming' | 'no-data'
export type SortKey = 'best-deal' | 'cheapest' | 'alpha' | 'most-cities'

export const STATUS_FILTERS: ReadonlyArray<{ value: StatusFilter; label: string }> = [
  { value: 'all', label: 'All statuses' },
  { value: 'deals', label: 'Deals Only' },
  { value: 'has-data', label: 'Has Data' },
  { value: 'warming', label: 'Warming Up' },
  { value: 'no-data', label: 'No Data' },
]

export const SORT_KEYS: ReadonlyArray<{ value: SortKey; label: string }> = [
  { value: 'best-deal', label: 'Best Deal %' },
  { value: 'cheapest', label: 'Cheapest Fare' },
  { value: 'alpha', label: 'Alphabetical' },
  { value: 'most-cities', label: 'Most Cities' },
]

export interface DirectoryQuery {
  search: string
  region: string // 'all' or a region name
  status: StatusFilter
  sort: SortKey
}

export const DEFAULT_QUERY: DirectoryQuery = { search: '', region: 'all', status: 'all', sort: 'best-deal' }

/** Lowercase, strip diacritics and punctuation so 'cote' finds "Côte d'Ivoire". */
export function normalizeText(value: string): string {
  return value
    .normalize('NFD')
    .replace(/[̀-ͯ]/g, '')
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, ' ')
    .trim()
}

/** Searchable text per nation: name, ISO2, region, plus every monitored city name and code. */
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

export function matchesStatus(n: NationSummary, status: StatusFilter): boolean {
  switch (status) {
    case 'all':
      return true
    case 'deals':
      return isDeal(n.best_deal)
    case 'has-data':
      return n.coverage !== 'NO_DATA'
    case 'warming':
      return n.coverage === 'WARMING_UP'
    case 'no-data':
      return n.coverage === 'NO_DATA'
  }
}

export function matchesSearch(n: NationSummary, search: string, index: Map<string, string>): boolean {
  const q = normalizeText(search)
  if (!q) return true
  const hay = index.get(n.iso2) ?? ` ${normalizeText(`${n.name} ${n.iso2}`)} `
  // Every query word must prefix-match some word ("san mar" -> San Marino).
  return q.split(' ').every((word) => hay.includes(` ${word}`))
}

const byName = (a: NationSummary, b: NationSummary) => a.name.localeCompare(b.name, 'en')
const coverageRank: Record<NationSummary['coverage'], number> = { LIVE: 0, WARMING_UP: 1, NO_DATA: 2 }

export function compareNations(sort: SortKey): (a: NationSummary, b: NationSummary) => number {
  switch (sort) {
    case 'alpha':
      return byName
    case 'most-cities':
      return (a, b) => b.city_count - a.city_count || byName(a, b)
    case 'cheapest':
      return (a, b) => {
        const pa = a.cheapest?.price_usd ?? Number.POSITIVE_INFINITY
        const pb = b.cheapest?.price_usd ?? Number.POSITIVE_INFINITY
        return pa - pb || byName(a, b)
      }
    case 'best-deal':
      return (a, b) => {
        const da = a.best_deal?.drop_pct ?? null
        const db = b.best_deal?.drop_pct ?? null
        if (da !== null && db !== null) return db - da || byName(a, b)
        if (da !== null) return -1
        if (db !== null) return 1
        // No verified deal on either side: warming (more history first) before no-data.
        return coverageRank[a.coverage] - coverageRank[b.coverage] || b.warmup_days - a.warmup_days || byName(a, b)
      }
  }
}

export function queryNations(
  nations: readonly NationSummary[],
  query: DirectoryQuery,
  index: Map<string, string>,
): NationSummary[] {
  return nations
    .filter(
      (n) =>
        (query.region === 'all' || n.region === query.region) &&
        matchesStatus(n, query.status) &&
        matchesSearch(n, query.search, index),
    )
    .sort(compareNations(query.sort))
}

/** Regions in first-appearance (master) order. */
export function regionsOf(nations: readonly NationSummary[]): string[] {
  const seen: string[] = []
  for (const n of nations) if (!seen.includes(n.region)) seen.push(n.region)
  return seen
}
