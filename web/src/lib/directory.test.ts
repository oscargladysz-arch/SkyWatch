import { describe, expect, it } from 'vitest'
import type { NationSummary, RouteRef } from '../types/bundles'
import { loadSummary } from '../test/fixtures'
import { DEAL_TIERS } from './colors'
import { DEFAULT_QUERY, buildSearchIndex, compareNations, matchesStatus, normalizeText, queryNations, regionsOf } from './directory'

function ref(partial: Partial<RouteRef>): RouteRef {
  return {
    key: 'JFK-XXX', origin: 'JFK', city: 'XXX', city_name: 'X', iso2: 'XX', nation: 'X', status: 'VERIFIED',
    window: 'strict', price_usd: 500, depart_date: '2027-01-14', return_date: '2027-01-18', nights: 4, sample_days: 10,
    drop_pct: 10, deal_score: 62.5, tier: 'GOOD_DEAL', color: '#A3E635', provisional_value_score: 50, provisional_color: '#FBBF24',
    ...partial,
  }
}

function nation(partial: Partial<NationSummary> & Pick<NationSummary, 'iso2' | 'name'>): NationSummary {
  return {
    region: 'Europe', continent: 'Europe', centroid: { lat: 0, lon: 0 }, is_gateway: false, gateway_note: null,
    restricted: false, restriction_note: null, coverage: 'NO_DATA', city_count: 1, cities: ['XXX'], routes_total: 6,
    routes_with_fares: 0, routes_verified: 0, warmup_days: 0, cheapest: null, best_deal: null, best_origin: null,
    ...partial,
  }
}

const steal = nation({ iso2: 'AA', name: 'Alpha', coverage: 'LIVE', city_count: 3, best_deal: ref({ drop_pct: 35, tier: 'STEAL' }), cheapest: ref({ price_usd: 410 }) })
const typical = nation({ iso2: 'BB', name: 'Bravo', coverage: 'LIVE', city_count: 1, best_deal: ref({ drop_pct: 1, tier: 'TYPICAL' }), cheapest: ref({ price_usd: 300 }) })
const warming = nation({ iso2: 'CC', name: 'Côte Charlie', coverage: 'WARMING_UP', city_count: 2, warmup_days: 4, cheapest: ref({ status: 'WARMING_UP', price_usd: 900, drop_pct: null, tier: null }) })
const warming2 = nation({ iso2: 'DD', name: 'Delta', coverage: 'WARMING_UP', warmup_days: 6, region: 'Caribbean' })
const empty = nation({ iso2: 'EE', name: 'Echo', coverage: 'NO_DATA', city_count: 5 })
const ALL = [steal, typical, warming, warming2, empty]
const index = buildSearchIndex(ALL, [
  { city: 'ABJ', city_name: 'Abidjan', iso2: 'CC', nation: 'Côte Charlie', lat: 0, lon: 0, is_gateway: false, status: 'WARMING_UP', best: null },
])

describe('status filters', () => {
  it('Deals Only keeps nations whose best deal is STEAL / GREAT_DEAL / GOOD_DEAL', () => {
    expect(ALL.filter((n) => matchesStatus(n, 'deals')).map((n) => n.iso2)).toEqual(['AA'])
  })
  it('Has Data / Warming Up / No Data follow nation coverage', () => {
    expect(ALL.filter((n) => matchesStatus(n, 'has-data')).map((n) => n.iso2)).toEqual(['AA', 'BB', 'CC', 'DD'])
    expect(ALL.filter((n) => matchesStatus(n, 'warming')).map((n) => n.iso2)).toEqual(['CC', 'DD'])
    expect(ALL.filter((n) => matchesStatus(n, 'no-data')).map((n) => n.iso2)).toEqual(['EE'])
    expect(ALL.filter((n) => matchesStatus(n, 'all'))).toHaveLength(5)
  })
})

describe('sorting', () => {
  const sorted = (key: Parameters<typeof compareNations>[0]) => [...ALL].sort(compareNations(key)).map((n) => n.iso2)
  it('Best Deal %: verified drops first (desc), then warming by history, then no-data', () => {
    expect(sorted('best-deal')).toEqual(['AA', 'BB', 'DD', 'CC', 'EE'])
  })
  it('Cheapest Fare: ascending price, nations without fares last', () => {
    expect(sorted('cheapest')).toEqual(['BB', 'AA', 'CC', 'DD', 'EE'])
  })
  it('Alphabetical and Most Cities', () => {
    expect(sorted('alpha')).toEqual(['AA', 'BB', 'CC', 'DD', 'EE'])
    expect(sorted('most-cities')).toEqual(['EE', 'AA', 'CC', 'BB', 'DD'])
  })
})

describe('search', () => {
  it('normalizes diacritics and punctuation', () => {
    expect(normalizeText("Côte d'Ivoire")).toBe('cote d ivoire')
  })
  it('matches name, ISO code, region and city names by word prefix', () => {
    const find = (search: string) => queryNations(ALL, { ...DEFAULT_QUERY, search, sort: 'alpha' }, index).map((n) => n.iso2)
    expect(find('cote')).toEqual(['CC'])
    expect(find('abid')).toEqual(['CC'])
    expect(find('dd')).toEqual(['DD'])
    expect(find('carib')).toEqual(['DD'])
    expect(find('zzz')).toEqual([])
    expect(find('')).toHaveLength(5)
  })
  it('combines search, region and status', () => {
    expect(queryNations(ALL, { search: '', region: 'Caribbean', status: 'warming', sort: 'alpha' }, index).map((n) => n.iso2)).toEqual(['DD'])
  })
})

describe('against the exported summary.json', () => {
  const summary = loadSummary()
  const idx = buildSearchIndex(summary.nations, summary.globe.points)

  it('every sort keeps all 167 nations', () => {
    for (const sort of ['best-deal', 'cheapest', 'alpha', 'most-cities'] as const) {
      expect(queryNations(summary.nations, { ...DEFAULT_QUERY, sort }, idx)).toHaveLength(167)
    }
  })

  it('status buckets partition the nations', () => {
    const count = (status: Parameters<typeof matchesStatus>[1]) =>
      queryNations(summary.nations, { ...DEFAULT_QUERY, status }, idx).length
    expect(count('has-data') + count('no-data')).toBe(167)
    expect(count('warming')).toBe(summary.stats.nations_warming)
    expect(count('no-data')).toBe(summary.stats.nations_no_data)
    for (const n of queryNations(summary.nations, { ...DEFAULT_QUERY, status: 'deals' }, idx)) {
      expect(n.best_deal?.tier && DEAL_TIERS.has(n.best_deal.tier)).toBe(true)
    }
  })

  it('Best Deal % order is monotone over verified drops', () => {
    const drops = queryNations(summary.nations, DEFAULT_QUERY, idx)
      .map((n) => n.best_deal?.drop_pct)
      .filter((d): d is number => typeof d === 'number')
    expect(drops).toEqual([...drops].sort((a, b) => b - a))
  })

  it('regions come from the data in master order', () => {
    expect(regionsOf(summary.nations).length).toBe(new Set(summary.nations.map((n) => n.region)).size)
  })
})
