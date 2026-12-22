import { describe, expect, it } from 'vitest'
import type { GlobeArc, GlobePoint, Scores, TripType } from '../types/bundles'
import { loadSummary } from '../test/fixtures'
import { NO_DATA_COLOR, WARMING_COLOR, withAlpha } from './colors'
import { arcGradient, arcsByCity, isTripFilter, pointView, selectArcs } from './globeData'

const summary = loadSummary()
const arcs = summary.globe.arcs

const VERIFIED: Scores = {
  drop_pct: 10, deal_score: 62.5, tier: 'GOOD_DEAL', color: '#A3E635', provisional_value_score: 50, provisional_color: '#FBBF24',
}
const WARMING: Scores = {
  drop_pct: null, deal_score: null, tier: null, color: null, provisional_value_score: 61, provisional_color: '#C6D62B',
}

function arc(key: string, partial: Partial<GlobeArc>): GlobeArc {
  const status = partial.status ?? 'VERIFIED'
  return {
    key, slot: 'break_8@postgrad-2027', trip: 'break_8', break_id: 'postgrad-2027', label: 'After graduation, 8+ days',
    city: 'AAA', city_name: 'Aville', iso2: 'AA', nation: 'Alpha', status, price_usd: 700, depart_date: '2027-05-20',
    return_date: '2027-05-27', days: 8, origin: 'JFK', stops: 1, observed_at: '2026-12-08T07:00:00Z',
    sample_days: status === 'VERIFIED' ? 4 : 1, scores: status === 'VERIFIED' ? VERIFIED : WARMING, is_city_best: false,
    ...partial,
  }
}

function point(city: string, eligible: TripType[], best: GlobeArc | null = null): GlobePoint {
  return {
    city, city_name: city, iso2: 'AA', nation: 'Alpha', lat: 0, lon: 0, is_gateway: false, eligible,
    status: best ? best.status : 'NO_DATA', best,
  }
}

describe('arc selection', () => {
  it('"All trips" keeps exactly the city-best arcs, one per city with a price', () => {
    const drawn = selectArcs(arcs, { trip: 'all', minDrop: 0 })
    expect(drawn).toEqual(arcs.filter((a) => a.is_city_best))
    expect(new Set(drawn.map((a) => a.city)).size).toBe(drawn.length)
    expect(drawn).toHaveLength(new Set(arcs.map((a) => a.city)).size)
  })

  it('a trip type picks per city the VERIFIED arc with the highest deal score', () => {
    const cheapWarming = arc('AAA:w', { status: 'WARMING_UP', price_usd: 300 })
    const good = arc('AAA:good', { price_usd: 900, scores: { ...VERIFIED, deal_score: 70 } })
    const better = arc('AAA:better', { price_usd: 950, scores: { ...VERIFIED, deal_score: 80 } })
    const tie = arc('AAA:tie', { price_usd: 400, scores: { ...VERIFIED, deal_score: 80 } })
    const otherType = arc('AAA:lw', { trip: 'long_weekend', scores: { ...VERIFIED, deal_score: 99 }, is_city_best: true })
    const drawn = selectArcs([cheapWarming, good, better, tie, otherType], { trip: 'break_8', minDrop: 0 })
    expect(drawn.map((a) => a.key)).toEqual(['AAA:better'])
  })

  it('a trip type without a VERIFIED arc picks the cheapest, ties first', () => {
    const a = arc('BBB:1', { city: 'BBB', status: 'WARMING_UP', price_usd: 520 })
    const b = arc('BBB:2', { city: 'BBB', status: 'WARMING_UP', price_usd: 480 })
    const c = arc('BBB:3', { city: 'BBB', status: 'WARMING_UP', price_usd: 480 })
    const other = arc('CCC:1', { city: 'CCC', status: 'WARMING_UP', price_usd: 610 })
    expect(selectArcs([a, b, c, other], { trip: 'break_8', minDrop: 0 }).map((x) => x.key)).toEqual(['BBB:2', 'CCC:1'])
  })

  it('a trip type draws at most one arc per city, all of that type, in the generated data', () => {
    for (const trip of ['long_weekend', 'break_8', 'break_11'] as const) {
      const drawn = selectArcs(arcs, { trip, minDrop: 0 })
      expect(drawn.every((a) => a.trip === trip)).toBe(true)
      expect(new Set(drawn.map((a) => a.city)).size).toBe(drawn.length)
      expect(drawn).toHaveLength(new Set(arcs.filter((a) => a.trip === trip).map((a) => a.city)).size)
    }
  })

  it('the deal slider keeps VERIFIED arcs at or above the drop, after the pick', () => {
    for (const trip of ['all', 'break_8'] as const) {
      const drawn = selectArcs(arcs, { trip, minDrop: 20 })
      expect(drawn.every((a) => a.status === 'VERIFIED' && (a.scores.drop_pct ?? -Infinity) >= 20)).toBe(true)
    }
    const atLimit = arc('DDD:1', { city: 'DDD', scores: { ...VERIFIED, drop_pct: 20, deal_score: 75 } })
    const below = arc('EEE:1', { city: 'EEE', scores: { ...VERIFIED, drop_pct: 19.9, deal_score: 74.9 } })
    const warming = arc('FFF:1', { city: 'FFF', status: 'WARMING_UP' })
    expect(selectArcs([atLimit, below, warming], { trip: 'break_8', minDrop: 20 }).map((a) => a.key)).toEqual(['DDD:1'])
    expect(selectArcs([atLimit, below, warming], { trip: 'break_8', minDrop: 0 })).toHaveLength(3)
  })

  it('groups arcs by city in array order', () => {
    const byCity = arcsByCity(arcs)
    expect([...byCity.values()].flat()).toHaveLength(arcs.length)
    for (const [city, list] of byCity) expect(list.every((a) => a.city === city)).toBe(true)
  })

  it('accepts only the stored trip filters it knows', () => {
    expect(isTripFilter('all')).toBe(true)
    expect(isTripFilter('break_11')).toBe(true)
    expect(isTripFilter('ALL')).toBe(false)
    expect(isTripFilter('JFK')).toBe(false)
    expect(isTripFilter(null)).toBe(false)
  })
})

describe('points', () => {
  const lw = arc('AAA:lw', { trip: 'long_weekend', price_usd: 380, scores: { ...VERIFIED, color: '#4ADE80' }, is_city_best: true })
  const b8 = arc('AAA:b8', { status: 'WARMING_UP', price_usd: 640 })

  it('"All trips" follows the city\'s best trip', () => {
    expect(pointView(point('AAA', ['long_weekend', 'break_8'], lw), [lw, b8], 'all', 'deal')).toEqual({ color: '#4ADE80', kind: 'priced', trip: lw })
    expect(pointView(point('ZZZ', ['break_8']), undefined, 'all', 'deal')).toEqual({ color: NO_DATA_COLOR, kind: 'no-price', trip: null })
  })

  it('a trip type follows the city\'s arc of that type', () => {
    const view = pointView(point('AAA', ['long_weekend', 'break_8'], lw), [lw, b8], 'break_8', 'deal')
    expect(view).toEqual({ color: WARMING_COLOR, kind: 'priced', trip: b8 })
    expect(pointView(point('AAA', ['long_weekend', 'break_8'], lw), [lw, b8], 'break_8', 'preview').color).toBe('#C6D62B')
  })

  it('a city without the type is not-eligible and an eligible city without an arc is no-price', () => {
    const p = point('AAA', ['break_8', 'break_11'], b8)
    expect(pointView(p, [b8], 'long_weekend', 'deal')).toEqual({ color: NO_DATA_COLOR, kind: 'not-eligible', trip: null })
    expect(pointView(p, [b8], 'break_11', 'deal')).toEqual({ color: NO_DATA_COLOR, kind: 'no-price', trip: null })
  })

  it('every generated point with a price is priced under "All trips"', () => {
    const byCity = arcsByCity(arcs)
    for (const p of summary.globe.points) {
      const view = pointView(p, byCity.get(p.city), 'all', 'deal')
      expect(view.kind).toBe(p.best ? 'priced' : 'no-price')
      expect(view.trip?.key ?? null).toBe(p.best?.key ?? null)
    }
  })
})

describe('arc colors', () => {
  const verified = arc('AAA:v', { scores: { ...VERIFIED, color: '#34E07D' } })
  const warming = arc('AAA:w', { status: 'WARMING_UP' })

  it('fade from home to the city', () => {
    expect(arcGradient(verified, 'deal', 'normal')).toEqual([withAlpha('#34E07D', 0.08), withAlpha('#34E07D', 0.78)])
    expect(arcGradient(verified, 'deal', 'focus')).toEqual([withAlpha('#34E07D', 0.6), withAlpha('#34E07D', 1)])
    expect(arcGradient(verified, 'deal', 'dim')).toEqual([withAlpha('#34E07D', 0.02), withAlpha('#34E07D', 0.1)])
  })

  it('mute warming arcs in deal mode and color them by preview score in preview mode', () => {
    expect(arcGradient(warming, 'deal', 'normal')).toEqual([withAlpha(WARMING_COLOR, 0.04), withAlpha(WARMING_COLOR, 0.32)])
    expect(arcGradient(warming, 'preview', 'normal')).toEqual([withAlpha('#C6D62B', 0.08), withAlpha('#C6D62B', 0.78)])
  })
})
