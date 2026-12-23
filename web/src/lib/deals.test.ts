import { describe, expect, it } from 'vitest'
import type { Scores } from '../types/bundles'
import { loadSummary } from '../test/fixtures'
import { NO_DATA_COLOR, WARMING_COLOR } from './colors'
import { SOURCE_LABELS, SOURCE_TITLES, activeTripTypes, isDeal, tripColor, warmupDays, warmupText, warmupTitle } from './deals'

const scores = (partial: Partial<Scores>): Scores => ({
  drop_pct: null, deal_score: null, tier: null, color: null, provisional_value_score: null, provisional_color: null, ...partial,
})

describe('trip colors', () => {
  const verified = { status: 'VERIFIED' as const, scores: scores({ drop_pct: 26.2, tier: 'GREAT_DEAL', color: '#34E07D', provisional_color: '#A3E635' }) }
  const warming = { status: 'WARMING_UP' as const, scores: scores({ provisional_color: '#C6D62B' }) }
  const none = { status: 'NO_DATA' as const, scores: scores({}) }

  it('deal mode colors a VERIFIED trip by its deal score and a warming trip cyan', () => {
    expect(tripColor(verified)).toBe('#34E07D')
    expect(tripColor(warming, 'deal')).toBe(WARMING_COLOR)
    expect(tripColor(none, 'deal')).toBe(NO_DATA_COLOR)
  })

  it('preview mode colors every trip with a price by its preview score', () => {
    expect(tripColor(verified, 'preview')).toBe('#A3E635')
    expect(tripColor(warming, 'preview')).toBe('#C6D62B')
    expect(tripColor(none, 'preview')).toBe(NO_DATA_COLOR)
  })

  it('a deal is VERIFIED with a STEAL, GREAT_DEAL or GOOD_DEAL tier', () => {
    expect(isDeal(verified)).toBe(true)
    expect(isDeal({ status: 'VERIFIED', scores: scores({ tier: 'TYPICAL' }) })).toBe(false)
    expect(isDeal({ status: 'WARMING_UP', scores: scores({ tier: 'STEAL' }) })).toBe(false)
    expect(isDeal(null)).toBe(false)
  })
})

describe('texts', () => {
  it('counts the days with a price against the requirement', () => {
    expect(warmupText(2, 3)).toBe('Warming up, 2 of 3 days')
    expect(warmupText(5, 3)).toBe('Warming up, 3 of 3 days')
    expect(warmupText(0, 1)).toBe('Warming up, 0 of 1 day')
    expect(warmupDays(5, 3)).toEqual({ done: 3, text: '3 of 3 days' })
    expect(warmupDays(-1, 7)).toEqual({ done: 0, text: '0 of 7 days' })
  })

  it('explains why a price seen today for the first time counts as 0 days', () => {
    expect(warmupTitle(3)).toBe('A deal score needs a price on 3 earlier days. The price of a day counts from the next day on.')
    expect(warmupTitle(1)).toBe('A deal score needs a price on 1 earlier day. The price of a day counts from the next day on.')
  })
})

describe('fare sources', () => {
  it('labels each source and says what its price is', () => {
    expect(SOURCE_LABELS).toEqual({ kiwi: 'Kiwi.com', demo: 'Demo price', mock: 'Mock price' })
    expect(SOURCE_TITLES).toEqual({
      kiwi: 'A live fare from Kiwi.com',
      demo: 'A made-up price from the demo data, not a looked-up fare',
      mock: 'A price from the fake source of a mock run, not a looked-up fare',
    })
  })
})

describe('active trip types', () => {
  const { calendar } = loadSummary()

  it('lists the trip types with an active slot in trip type order', () => {
    const active = activeTripTypes(calendar)
    expect(active.map((t) => t.trip)).toEqual(
      calendar.trip_types.filter((t) => calendar.slots.some((s) => s.trip === t.trip)).map((t) => t.trip),
    )
    expect(active.length).toBeGreaterThan(0)
  })

  it('drops a trip type without a slot', () => {
    const slots = calendar.slots.filter((s) => s.trip !== 'break_11')
    expect(activeTripTypes({ trip_types: calendar.trip_types, slots }).map((t) => t.trip)).not.toContain('break_11')
    expect(activeTripTypes({ trip_types: calendar.trip_types, slots: [] })).toEqual([])
  })
})
