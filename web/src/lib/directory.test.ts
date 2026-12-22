import { describe, expect, it } from 'vitest'
import type { GlobeArc, GlobePoint, NationSummary, Scores, TripRef, TripType } from '../types/bundles'
import { loadSummary, masterIsoCodes } from '../test/fixtures'
import { isDeal } from './deals'
import {
  DEFAULT_QUERY,
  type DirectoryQuery,
  type DirectoryRow,
  type StatusFilter,
  buildSearchIndex,
  directoryRows,
  eligibleTripsByNation,
  matchesTrip,
  normalizeText,
  regionsOf,
  tripsByNation,
} from './directory'
import { selectArcs } from './globeData'

const VERIFIED_SCORES: Scores = {
  drop_pct: 10, deal_score: 62.5, tier: 'GOOD_DEAL', color: '#A3E635', provisional_value_score: 50, provisional_color: '#FBBF24',
}
const WARMING_SCORES: Scores = {
  drop_pct: null, deal_score: null, tier: null, color: null, provisional_value_score: 55, provisional_color: '#E4CC2C',
}

/** A trip with a price, as the summary holds it: an arc of the globe. */
function arc(partial: Partial<Omit<TripRef, 'scores'>> & { scores?: Partial<Scores> }): GlobeArc {
  const { scores, ...rest } = partial
  const status = rest.status ?? 'VERIFIED'
  return {
    key: 'XXX:long_weekend', slot: 'long_weekend', trip: 'long_weekend', break_id: null, label: 'Long weekend',
    city: 'XXX', city_name: 'X', iso2: 'XX', nation: 'X', status, price_usd: 500, depart_date: '2027-06-03',
    return_date: '2027-06-06', days: 4, origin: 'EWR', stops: 0, observed_at: '2026-12-08T07:00:00Z',
    sample_days: status === 'VERIFIED' ? 5 : 2, is_city_best: false,
    ...rest,
    scores: { ...(status === 'VERIFIED' ? VERIFIED_SCORES : WARMING_SCORES), ...scores },
  }
}

/** The directory reads the name, the place and the number of trips of a nation; its trips come from the arcs. */
function nation(partial: Partial<NationSummary> & Pick<NationSummary, 'iso2' | 'name'>): NationSummary {
  return {
    region: 'Europe', continent: 'Europe', centroid: { lat: 0, lon: 0 }, is_gateway: false, gateway_note: null,
    restricted: false, restriction_note: null, coverage: 'NO_DATA', city_count: 1, cities: ['XXX'], trips_total: 3,
    trips_with_fares: 0, trips_verified: 0, warmup_days: 0, cheapest: null, best_deal: null,
    by_trip: { long_weekend: null, break_8: null, break_11: null },
    ...partial,
  }
}

function point(iso2: string, city: string, cityName: string, eligible: TripType[]): GlobePoint {
  return { city, city_name: cityName, iso2, nation: iso2, lat: 0, lon: 0, is_gateway: false, eligible, status: 'NO_DATA', best: null }
}

// Alpha: a steal on a long weekend, and two breaks of 8+ days of which the dearer one is the deal.
const alphaSteal = arc({ iso2: 'AA', price_usd: 410, scores: { drop_pct: 35, tier: 'STEAL', deal_score: 93.8 } })
const alphaSpring = arc({ iso2: 'AA', trip: 'break_8', price_usd: 390, scores: { drop_pct: -2, tier: 'TYPICAL', deal_score: 47.5 } })
const alphaSummer = arc({ iso2: 'AA', trip: 'break_8', price_usd: 950, scores: { drop_pct: 8, tier: 'GOOD_DEAL', deal_score: 60 } })
// Bravo: a break at its usual price, and a cheaper one that is warming up (too far for a long weekend).
const bravoBreak = arc({ iso2: 'BB', trip: 'break_8', price_usd: 300, scores: { drop_pct: 1, tier: 'TYPICAL', deal_score: 51.3 } })
const bravoNew = arc({ iso2: 'BB', trip: 'break_8', price_usd: 280, status: 'WARMING_UP' })
// Côte Charlie: two cities, everything warming up.
const charlieBreak = arc({ iso2: 'CC', city: 'ABJ', trip: 'break_8', status: 'WARMING_UP', price_usd: 900 })
const charlieLong = arc({ iso2: 'CC', city: 'YYY', trip: 'break_11', status: 'WARMING_UP', price_usd: 1200 })
// Delta: warming up, the cheapest trip of all, in another region.
const deltaBreak = arc({ iso2: 'DD', trip: 'break_8', status: 'WARMING_UP', price_usd: 250 })

const ALL = [
  nation({ iso2: 'AA', name: 'Alpha', trips_total: 4 }),
  nation({ iso2: 'BB', name: 'Bravo', trips_total: 2 }),
  nation({ iso2: 'CC', name: 'Côte Charlie', city_count: 2, cities: ['ABJ', 'YYY'], trips_total: 6 }),
  nation({ iso2: 'DD', name: 'Delta', region: 'Caribbean', trips_total: 2 }),
  nation({ iso2: 'EE', name: 'Echo', trips_total: 9 }), // no price, the most trips
]
const TRIPS = tripsByNation([alphaSteal, alphaSpring, alphaSummer, bravoBreak, bravoNew, charlieBreak, charlieLong, deltaBreak])
const POINTS = [
  point('AA', 'AAA', 'Aville', ['long_weekend', 'break_8', 'break_11']),
  point('BB', 'BBB', 'Bville', ['break_8', 'break_11']),
  point('CC', 'ABJ', 'Abidjan', ['break_8', 'break_11']),
  point('CC', 'YYY', 'Yville', ['long_weekend', 'break_8', 'break_11']),
  point('DD', 'DDD', 'Dville', ['break_8', 'break_11']),
  point('EE', 'EEE', 'Eville', ['break_11']),
]
const index = buildSearchIndex(ALL, POINTS)
const eligible = eligibleTripsByNation(POINTS)
const ids = (rows: readonly DirectoryRow[]) => rows.map((r) => r.nation.iso2)
const rowsOf = (q: Partial<DirectoryQuery>) => directoryRows(ALL, TRIPS, { ...DEFAULT_QUERY, ...q }, index, eligible)
const query = (q: Partial<DirectoryQuery>) => ids(rowsOf(q))

describe('the trip a row shows', () => {
  const shown = (iso2: string, q: Partial<DirectoryQuery> = {}) => rowsOf(q).find((r) => r.nation.iso2 === iso2)?.trip

  it('is the best deal, else the cheapest trip', () => {
    expect(shown('AA')).toBe(alphaSteal)
    expect(shown('BB')).toBe(bravoBreak) // the cheaper trip has no deal score yet
    expect(shown('CC')).toBe(charlieBreak)
    expect(shown('EE')).toBeNull()
  })

  it('is chosen in the same way among the trips of a type', () => {
    expect(shown('AA', { trip: 'break_8' })).toBe(alphaSummer)
    expect(shown('BB', { trip: 'break_8' })).toBe(bravoBreak)
    expect(shown('CC', { trip: 'break_11' })).toBe(charlieLong)
    expect(shown('CC', { trip: 'long_weekend' })).toBeNull()
  })

  it('is the cheapest trip when the rows are sorted by price', () => {
    expect(shown('AA', { sort: 'cheapest' })).toBe(alphaSpring)
    expect(shown('BB', { sort: 'cheapest' })).toBe(bravoNew)
    expect(shown('AA', { sort: 'cheapest', trip: 'long_weekend' })).toBe(alphaSteal)
  })

  it('stays the deal with "Deals only", whatever the order', () => {
    expect(shown('AA', { sort: 'cheapest', status: 'deals' })).toBe(alphaSteal)
    expect(shown('AA', { sort: 'cheapest', status: 'deals', trip: 'break_8' })).toBe(alphaSummer)
  })
})

describe('trip type filter', () => {
  it('collects the eligible trip types of every city of a nation', () => {
    expect([...(eligible.get('CC') ?? [])].sort()).toEqual(['break_11', 'break_8', 'long_weekend'])
    expect([...(eligible.get('EE') ?? [])]).toEqual(['break_11'])
  })

  it('hides nations without a city eligible for the type', () => {
    expect(query({ trip: 'long_weekend', sort: 'alpha' })).toEqual(['AA', 'CC'])
    expect(query({ trip: 'break_11', sort: 'alpha' })).toEqual(['AA', 'BB', 'CC', 'DD', 'EE'])
    expect(matchesTrip(nation({ iso2: 'ZZ', name: 'Zulu' }), 'all', eligible)).toBe(true)
    expect(matchesTrip(nation({ iso2: 'ZZ', name: 'Zulu' }), 'break_8', eligible)).toBe(false)
  })
})

describe('status filters', () => {
  it('read the best trip of the nation', () => {
    const statusOf = (status: StatusFilter) => query({ status, sort: 'alpha' })
    expect(statusOf('deals')).toEqual(['AA'])
    expect(statusOf('has-data')).toEqual(['AA', 'BB', 'CC', 'DD'])
    expect(statusOf('warming')).toEqual(['CC', 'DD'])
    expect(statusOf('no-data')).toEqual(['EE'])
    expect(statusOf('all')).toHaveLength(5)
  })

  it('read its best trip of the chosen type, among the nations within reach', () => {
    const statusOf = (status: StatusFilter, trip: TripType) => query({ status, trip, sort: 'alpha' })
    expect(statusOf('deals', 'break_8')).toEqual(['AA']) // its cheapest trip of the type is no deal
    expect(statusOf('deals', 'long_weekend')).toEqual(['AA'])
    expect(statusOf('has-data', 'break_8')).toEqual(['AA', 'BB', 'CC', 'DD'])
    expect(statusOf('warming', 'break_8')).toEqual(['CC', 'DD'])
    expect(statusOf('no-data', 'break_8')).toEqual([])
    expect(statusOf('no-data', 'long_weekend')).toEqual(['CC'])
    expect(statusOf('has-data', 'break_11')).toEqual(['CC'])
  })

  it('stay the same when the rows are sorted by price', () => {
    for (const status of ['deals', 'has-data', 'warming', 'no-data'] as const) {
      expect(new Set(query({ status, sort: 'cheapest' }))).toEqual(new Set(query({ status })))
    }
  })
})

describe('sorting', () => {
  it('Best deal %: drops descending, then rows without a deal score by price, rows without a price last', () => {
    expect(query({ sort: 'best-deal' })).toEqual(['AA', 'BB', 'DD', 'CC', 'EE'])
    expect(query({ sort: 'best-deal', trip: 'break_8' })).toEqual(['AA', 'BB', 'DD', 'CC'])
    expect(query({ sort: 'best-deal', trip: 'break_11' })).toEqual(['CC', 'AA', 'BB', 'DD', 'EE'])
  })

  it('Cheapest price: ascending, rows without a price last', () => {
    expect(query({ sort: 'cheapest' })).toEqual(['DD', 'BB', 'AA', 'CC', 'EE'])
    expect(query({ sort: 'cheapest', trip: 'long_weekend' })).toEqual(['AA', 'CC'])
  })

  it('Alphabetical and Most trips, ties alphabetical', () => {
    expect(query({ sort: 'alpha' })).toEqual(['AA', 'BB', 'CC', 'DD', 'EE'])
    expect(query({ sort: 'most-trips' })).toEqual(['EE', 'CC', 'AA', 'BB', 'DD'])
  })
})

describe('search', () => {
  it('normalizes diacritics and punctuation', () => {
    expect(normalizeText("Côte d'Ivoire")).toBe('cote d ivoire')
  })

  it('matches name, ISO code, region and city names and codes by word prefix', () => {
    const find = (search: string) => query({ search, sort: 'alpha' })
    expect(find('cote')).toEqual(['CC'])
    expect(find('abid')).toEqual(['CC'])
    expect(find('abj')).toEqual(['CC'])
    expect(find('dd')).toEqual(['DD'])
    expect(find('carib')).toEqual(['DD'])
    expect(find('cote char')).toEqual(['CC'])
    expect(find('zzz')).toEqual([])
    expect(find('')).toHaveLength(5)
  })

  it('combines search, region, trip type and status', () => {
    expect(query({ region: 'Caribbean', status: 'warming', sort: 'alpha' })).toEqual(['DD'])
    expect(query({ trip: 'long_weekend', status: 'no-data', sort: 'alpha' })).toEqual(['CC'])
  })
})

describe('against the generated summary.json', () => {
  const summary = loadSummary()
  const { arcs, points } = summary.globe
  const trips = tripsByNation(arcs)
  const idx = buildSearchIndex(summary.nations, points)
  const elig = eligibleTripsByNation(points)
  const run = (q: Partial<DirectoryQuery>) => directoryRows(summary.nations, trips, { ...DEFAULT_QUERY, ...q }, idx, elig)
  const total = masterIsoCodes().length
  const TYPES = ['long_weekend', 'break_8', 'break_11'] as const

  it('lists every nation of the master list with every sort', () => {
    expect(summary.nations).toHaveLength(total)
    for (const sort of ['best-deal', 'cheapest', 'alpha', 'most-trips'] as const) {
      expect(run({ sort })).toHaveLength(total)
    }
  })

  it('shows the trips the backend picked: best_deal or cheapest, and by price cheapest or by_trip[T]', () => {
    const shown = (q: Partial<DirectoryQuery>) => run(q).map(({ nation, trip }) => [nation.iso2, trip?.key ?? null])
    const picked = (q: Partial<DirectoryQuery>, pick: (n: NationSummary) => TripRef | null) =>
      run(q).map(({ nation }) => [nation.iso2, pick(nation)?.key ?? null])
    expect(shown({})).toEqual(picked({}, (n) => n.best_deal ?? n.cheapest))
    expect(shown({ sort: 'cheapest' })).toEqual(picked({ sort: 'cheapest' }, (n) => n.cheapest))
    for (const trip of TYPES) {
      expect(shown({ sort: 'cheapest', trip })).toEqual(picked({ sort: 'cheapest', trip }, (n) => n.by_trip[trip]))
    }
  })

  it('splits the nations into status buckets', () => {
    const count = (status: StatusFilter) => run({ status }).length
    expect(count('has-data') + count('no-data')).toBe(total)
    expect(count('warming')).toBe(summary.stats.nations_warming)
    expect(count('no-data')).toBe(summary.stats.nations_no_data)
  })

  it('lists with "Deals only" every nation that the globe shows with a deal, and only deals', () => {
    for (const trip of ['all', ...TYPES] as const) {
      const onGlobe = new Set(selectArcs(arcs, { trip, minDrop: 0 }).filter(isDeal).map((a) => a.iso2))
      expect(onGlobe.size).toBeGreaterThan(0)
      for (const sort of ['best-deal', 'cheapest'] as const) {
        const rows = run({ trip, sort, status: 'deals' })
        expect(new Set(ids(rows))).toEqual(onGlobe)
        expect(rows.every((r) => isDeal(r.trip))).toBe(true)
      }
    }
    // The case that needs the rule: a nation whose cheapest trip of the type is not its deal.
    expect(run({ trip: 'break_11', status: 'deals' }).some((r) => !isDeal(r.nation.by_trip.break_11))).toBe(true)
  })

  it('lists for a trip type exactly the nations with an eligible city', () => {
    for (const trip of TYPES) {
      const expected = new Set(points.filter((p) => p.eligible.includes(trip)).map((p) => p.iso2))
      expect(new Set(ids(run({ trip })))).toEqual(expected)
    }
  })

  it('orders Best deal % by the drop of the shown trip', () => {
    for (const trip of ['all', ...TYPES] as const) {
      const drops = run({ trip })
        .map((r) => r.trip?.scores.drop_pct)
        .filter((d): d is number => typeof d === 'number')
      expect(drops).toEqual([...drops].sort((a, b) => b - a))
    }
  })

  it('takes the regions from the data in master order', () => {
    expect(regionsOf(summary.nations)).toHaveLength(new Set(summary.nations.map((n) => n.region)).size)
  })
})
