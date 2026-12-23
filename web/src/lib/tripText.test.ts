import { describe, expect, it } from 'vitest'
import type { Bags, FlightView, NoDataReason, TripRef, TripType, TripTypeInfo } from '../types/bundles'
import { loadSummary } from '../test/fixtures'
import {
  bagsText,
  byTripRow,
  cheapestOfText,
  compareTitle,
  distanceText,
  homeAirportsText,
  legText,
  limitText,
  listLabel,
  maxStopsText,
  nationText,
  noDataText,
  reachText,
  tripTypeText,
} from './tripText'

const summary = loadSummary()
const { settings } = summary
const tripTypes = summary.calendar.trip_types
const typeInfo = (trip: TripType): TripTypeInfo => {
  const info = tripTypes.find((t) => t.trip === trip)
  if (!info) throw new Error(`trip type ${trip} is not in the test data`)
  return info
}
const longWeekend = typeInfo('long_weekend')
const break8 = typeInfo('break_8')
const break11 = typeInfo('break_11')
const noLimit: TripTypeInfo = { ...break11, max_travel_minutes: null, return_max_travel_minutes: null }

describe('the test data mirrors tests/fixtures/settings.yaml', () => {
  it('allows more time on the way back for a long weekend and the 8-day break, and not for the 11-day break', () => {
    expect([longWeekend.max_travel_minutes, longWeekend.return_max_travel_minutes]).toEqual([360, 405])
    expect([break8.max_travel_minutes, break8.return_max_travel_minutes]).toEqual([600, 645])
    expect([break11.max_travel_minutes, break11.return_max_travel_minutes]).toEqual([1440, 1440])
    expect(settings.fare_ttl_hours).toBe(168)
  })
})

describe('words for a flight', () => {
  const flight: FlightView = {
    from: 'JFK', to: 'KEF', departs: '2027-06-03T23:10', arrives: '2027-06-04T08:55', minutes: 345, stops: [], airlines: ['Icelandair'],
  }

  it('gives the direction, the day, the travel time, where you change planes and the airlines the source names', () => {
    expect(legText('Out', flight)).toBe('Out Thu Jun 3, 5 h 45 min, nonstop, Icelandair')
    expect(legText('Back', { ...flight, airlines: [] })).toBe('Back Thu Jun 3, 5 h 45 min, nonstop')
    expect(legText('Out', { ...flight, minutes: 590, stops: ['DUB'], airlines: ['JetBlue', 'Aer Lingus'] })).toBe(
      'Out Thu Jun 3, 9 h 50 min, 1 stop (DUB), JetBlue and Aer Lingus',
    )
    expect(legText('Out', { ...flight, minutes: 1005, stops: ['LAX', 'NAN'] })).toBe('Out Thu Jun 3, 16 h 45 min, 2 stops (LAX, NAN), Icelandair')
    expect(legText('Out', { ...flight, minutes: 720, stops: ['LGW/LHR'] })).toBe('Out Thu Jun 3, 12 h, 1 stop (LGW/LHR), Icelandair')
  })

  it('writes the larger number of stops of both directions as an upper bound', () => {
    expect([0, 1, 2, 3].map(maxStopsText)).toEqual(['nonstop', 'up to 1 stop', 'up to 2 stops', 'up to 3 stops'])
  })

  it.each<[Bags, string]>([
    [{ personal_item: 0, cabin_bag: 0, checked_bag: 0 }, 'No bags included'],
    [{ personal_item: 1, cabin_bag: 0, checked_bag: 0 }, 'Personal item included'],
    [{ personal_item: 0, cabin_bag: 1, checked_bag: 0 }, 'Cabin bag included'],
    [{ personal_item: 0, cabin_bag: 0, checked_bag: 2 }, '2 checked bags included'],
    [{ personal_item: 1, cabin_bag: 1, checked_bag: 0 }, 'Personal item and cabin bag included'],
    [{ personal_item: 1, cabin_bag: 0, checked_bag: 1 }, 'Personal item and checked bag included'],
    [{ personal_item: 1, cabin_bag: 1, checked_bag: 1 }, 'Personal item, cabin bag and checked bag included'],
    [{ personal_item: 1, cabin_bag: 1, checked_bag: 2 }, 'Personal item, cabin bag and 2 checked bags included'],
    [{ personal_item: 2, cabin_bag: 2, checked_bag: 1 }, '2 personal items, 2 cabin bags and checked bag included'],
  ])('lists the bags of %o', (bags, text) => {
    expect(bagsText(bags)).toBe(text)
  })
})

describe('reasons without a price', () => {
  const reason = (no_data_reason: NoDataReason | null, info = longWeekend, { selfTransfer = false, ttl = settings.fare_ttl_hours, scrapes = 3 } = {}) =>
    noDataText({ no_data_reason, self_transfer: selfTransfer }, info, { fare_ttl_hours: ttl }, scrapes)

  it('names the rules that nothing in the last answer fits', () => {
    expect(reason('no_itinerary', longWeekend)).toBe(
      'The last answer from Kiwi.com had no trip that fits the dates, your departure hours, the home area and the limits of 6 h out and 6 h 45 min back.',
    )
    expect(reason('no_itinerary', break8)).toBe(
      'The last answer from Kiwi.com had no trip that fits the dates, your departure hours, the home area and the limits of 10 h out and 10 h 45 min back.',
    )
    expect(reason('no_itinerary', break11)).toBe(
      'The last answer from Kiwi.com had no trip that fits the dates, your departure hours, the home area and the limit of 24 h each way.',
    )
    expect(reason('no_itinerary', noLimit)).toBe(
      'The last answer from Kiwi.com had no trip that fits the dates, your departure hours and the home area.',
    )
  })

  it('adds that a self-transfer did not help either, when the search allowed one', () => {
    expect(reason('no_itinerary', longWeekend, { selfTransfer: true })).toBe(
      'The last answer from Kiwi.com had no trip that fits the dates, your departure hours, the home area and the limits of 6 h out and 6 h 45 min back, even with a self-transfer.',
    )
    expect(reason('no_itinerary', noLimit, { selfTransfer: true })).toBe(
      'The last answer from Kiwi.com had no trip that fits the dates, your departure hours and the home area, even with a self-transfer.',
    )
    expect(reason('lookup_failed', break11, { selfTransfer: true })).toBe(reason('lookup_failed'))
  })

  it('explains a failed check, an old result and a trip not checked yet', () => {
    expect(reason('lookup_failed')).toBe('The last check of this trip failed. SkyWatch tries again in one of the next scrapes.')
    expect(reason('stale')).toBe('The last check of this trip is more than 7 days old, or its dates have passed, so its result no longer counts.')
    expect(reason('stale', longWeekend, { ttl: 24 })).toBe(
      'The last check of this trip is more than 1 day old, or its dates have passed, so its result no longer counts.',
    )
    expect(reason('not_checked')).toBe('Not checked yet. SkyWatch gets to every trip within about 3 scrapes.')
    expect(reason('not_checked', longWeekend, { scrapes: 1 })).toBe('Not checked yet. SkyWatch gets to every trip within about 1 scrape.')
  })

  it('is null for a trip with a price', () => {
    expect(reason(null)).toBeNull()
  })
})

describe('trip type rules', () => {
  it('states the travel-time limit', () => {
    expect(limitText(longWeekend)).toBe('At most 6 h of travel each way (6 h 45 min on the way back), layovers included.')
    expect(limitText(break8)).toBe('At most 10 h of travel each way (10 h 45 min on the way back), layovers included.')
    expect(limitText(break11)).toBe('At most 24 h of travel each way, layovers included.')
    expect(limitText(noLimit)).toBe('No travel-time limit.')
  })

  it('says what the Google Flights link is for, and that it knows only the dates', () => {
    const others = 'Compare these dates at Google Flights. It may list flights that SkyWatch leaves out'
    expect(compareTitle(longWeekend)).toBe(`${others}, for example above the limits of 6 h out and 6 h 45 min back.`)
    expect(compareTitle(break8)).toBe(`${others}, for example above the limits of 10 h out and 10 h 45 min back.`)
    expect(compareTitle(break11)).toBe(`${others}, for example above the limit of 24 h each way.`)
    expect(compareTitle(noLimit)).toBe(`${others}.`)
  })

  it('describes each trip type', () => {
    expect(tripTypeText(longWeekend)).toBe('Leave on a Thursday, come back on Sunday: 4 days.')
    expect(tripTypeText(break8)).toBe('8 to 10 days inside a break.')
    expect(tripTypeText(break11)).toBe('11 to 21 days inside a break.')
    expect(tripTypeText({ ...break8, days_max: 8 })).toBe('8 days inside a break.')
    expect(tripTypeText({ ...break11, enabled: false })).toBe('Switched off.')
  })
})

describe('where a city is', () => {
  it('gives the distance and the shortest travel time the distance allows', () => {
    expect(distanceText({ distance_km: 2267.4, min_travel_minutes: 175 })).toBe('2,267 km from home, about 2 h 55 min each way at best.')
  })

  it('names the trip types a city is looked for and those it is too far for', () => {
    expect(reachText(['long_weekend', 'break_8', 'break_11'], tripTypes)).toBe('Close enough for every trip type.')
    expect(reachText(['break_8', 'break_11'], tripTypes)).toBe('Looked for: Break, 8+ days and Break, 11+ days. Too far for: Long weekend.')
    expect(reachText(['break_11'], tripTypes)).toBe('Looked for: Break, 11+ days. Too far for: Long weekend and Break, 8+ days.')
    expect(reachText([], tripTypes)).toBe('Too far for every trip type.')
  })

  it('leaves out a trip type that is switched off or that the city has without a limit', () => {
    const off = tripTypes.map((t) => (t.trip === 'long_weekend' ? { ...t, enabled: false } : t))
    expect(reachText(['break_8', 'break_11'], off)).toBe('Close enough for every trip type.')
    expect(reachText(['break_11'], off)).toBe('Looked for: Break, 11+ days. Too far for: Break, 8+ days.')
  })

  it('writes the home airport count as a word', () => {
    expect(homeAirportsText(6)).toBe('six home airports')
    expect(homeAirportsText(1)).toBe('one home airport')
    expect(cheapestOfText(6)).toBe('cheapest of your six home airports')
    expect(cheapestOfText(1)).toBe('cheapest of your one home airport')
    expect(cheapestOfText(12)).toBe('cheapest of your 12 home airports')
  })
})

describe('words for a nation', () => {
  const nation = { region: 'Caribbean', continent: 'Americas', trips_total: 5, trips_with_fares: 2, trips_verified: 1 }

  it('says where it is and how far its trips are', () => {
    expect(nationText(nation)).toBe('Caribbean, Americas. 2 of 5 trips have a price, 1 has a deal score.')
    expect(nationText({ ...nation, trips_verified: 2 })).toBe('Caribbean, Americas. 2 of 5 trips have a price, 2 have a deal score.')
    expect(nationText({ ...nation, trips_total: 1, trips_with_fares: 1, trips_verified: 0 })).toBe(
      'Caribbean, Americas. 1 of 1 trip has a price, none has a deal score.',
    )
    expect(nationText({ ...nation, region: 'Oceania', continent: 'Oceania', trips_with_fares: 0, trips_verified: 0 })).toBe(
      'Oceania. None of 5 trips has a price.',
    )
  })

  it('writes the label of a trip inside a sentence', () => {
    expect(listLabel('Spring break, 11+ days')).toBe('spring break 11+ days')
    expect(listLabel('Long weekend')).toBe('long weekend')
  })
})

describe('best price per trip type (§10.7)', () => {
  const NOW = Date.parse('2027-01-20T16:30:00Z')
  const rek: TripRef = {
    key: 'REK:long_weekend', slot: 'long_weekend', trip: 'long_weekend', break_id: null, label: 'Long weekend',
    city: 'REK', city_name: 'Reykjavik', iso2: 'IS', nation: 'Iceland', status: 'VERIFIED', price_usd: 338,
    depart_date: '2027-06-03', return_date: '2027-06-06', days: 4, origin: 'JFK', stops: 0, observed_at: '2027-01-20T16:00:00Z',
    sample_days: 6,
    scores: { drop_pct: 26.2, deal_score: 82.8, tier: 'GREAT_DEAL', color: '#34E07D', provisional_value_score: 84.8, provisional_color: '#2AE17C' },
  }
  const lim: TripRef = {
    ...rek, key: 'LIM:break_8@spring-2027', slot: 'break_8@spring-2027', trip: 'break_8', break_id: 'spring-2027',
    label: 'Spring break, 8+ days', city: 'LIM', city_name: 'Lima', iso2: 'PE', nation: 'Peru', status: 'WARMING_UP',
    price_usd: 598, depart_date: '2027-03-05', return_date: '2027-03-12', days: 8, stops: 1,
    observed_at: '2027-01-17T23:00:00Z', sample_days: 2,
    scores: { drop_pct: null, deal_score: null, tier: null, color: null, provisional_value_score: 46.2, provisional_color: '#FBB42A' },
  }
  const reykjavik = { eligible: ['long_weekend', 'break_8', 'break_11'] as TripType[], min_travel_minutes: 304 }
  const far = { eligible: ['break_8', 'break_11'] as TripType[], min_travel_minutes: 747 }
  const farther = { eligible: [] as TripType[], min_travel_minutes: 812 }

  it('gives the dates and the age of the cheapest trip of the type', () => {
    expect(byTripRow(longWeekend, rek, [reykjavik], NOW)).toEqual({ kind: 'priced', trip: rek, detail: 'Jun 3 to 6, under 1 h ago' })
    expect(byTripRow(break8, lim, [reykjavik], NOW)).toEqual({ kind: 'priced', trip: lim, detail: 'Mar 5 to 12, 2 d ago' })
  })

  it('says "no price" while a city qualifies and "too far" when none does', () => {
    expect(byTripRow(longWeekend, null, [reykjavik], NOW)).toEqual({ kind: 'no-price', trip: null, detail: null })
    expect(byTripRow(longWeekend, null, [farther, far], NOW)).toEqual({
      kind: 'too-far', trip: null, detail: 'Too far, about 12 h 27 min each way',
    })
  })
})
