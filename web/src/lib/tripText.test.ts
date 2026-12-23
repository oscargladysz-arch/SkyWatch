import { describe, expect, it } from 'vitest'
import type { Bags, FlightView, NoDataReason, TripRef, TripType, TripTypeInfo } from '../types/bundles'
import { loadSummary } from '../test/fixtures'
import {
  bagsText,
  byTripLine,
  cheapestOfText,
  compareTitle,
  eligibilityLine,
  flightDetailsText,
  flightTimesText,
  homeAirportsText,
  limitText,
  maxStopsText,
  noDataText,
  tooFarForLines,
  tooFarText,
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

  it('gives the day and the airports with their local times, and the days a landing is off', () => {
    expect(flightTimesText(flight)).toBe('Thu Jun 3, JFK 11:10 PM → KEF 8:55 AM +1')
    expect(flightTimesText({ ...flight, departs: '2027-06-03T08:25', arrives: '2027-06-03T17:35' })).toBe('Thu Jun 3, JFK 8:25 AM → KEF 5:35 PM')
    const syd = { ...flight, to: 'SYD', departs: '2027-03-04T21:00', arrives: '2027-03-06T07:45' }
    expect(flightTimesText(syd)).toBe('Thu Mar 4, JFK 9:00 PM → SYD 7:45 AM +2')
    const apw = { ...flight, from: 'APW', to: 'EWR', departs: '2027-03-13T01:05', arrives: '2027-03-12T22:40' }
    expect(flightTimesText(apw)).toBe('Sat Mar 13, APW 1:05 AM → EWR 10:40 PM −1')
  })

  it('gives the travel time, the airports where you change planes and the airlines the source names', () => {
    expect(flightDetailsText(flight)).toBe('5 h 45 min · nonstop · Icelandair')
    expect(flightDetailsText({ ...flight, airlines: [] })).toBe('5 h 45 min · nonstop')
    expect(flightDetailsText({ ...flight, minutes: 590, stops: ['DUB'], airlines: ['JetBlue', 'Aer Lingus'] })).toBe(
      '9 h 50 min · 1 stop (DUB) · JetBlue, Aer Lingus',
    )
    expect(flightDetailsText({ ...flight, minutes: 1005, stops: ['LAX', 'NAN'] })).toBe('16 h 45 min · 2 stops (LAX, NAN) · Icelandair')
    expect(flightDetailsText({ ...flight, minutes: 720, stops: ['LGW/LHR'] })).toBe('12 h · 1 stop (LGW/LHR) · Icelandair')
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
    expect(tripTypeText(longWeekend)).toBe('Long weekend: leave on a Thursday, come back on Sunday (4 days).')
    expect(tripTypeText(break8)).toBe('Break, 8+ days: 8 to 10 days inside a break.')
    expect(tripTypeText(break11)).toBe('Break, 11+ days: 11 to 21 days inside a break.')
    expect(tripTypeText({ ...break8, days_max: 8 })).toBe('Break, 8+ days: 8 days inside a break.')
    expect(tripTypeText({ ...break11, enabled: false })).toBe('Break, 11+ days: switched off.')
  })
})

describe('eligibility', () => {
  it('lists the trip types a city is looked for and those it is too far for', () => {
    expect(eligibilityLine(['long_weekend', 'break_8', 'break_11'], tripTypes)).toBe(
      'Looked for: Long weekend · Break, 8+ days · Break, 11+ days',
    )
    expect(eligibilityLine(['break_11'], tripTypes)).toBe('Looked for: Break, 11+ days')
    expect(tooFarForLines(['break_8', 'break_11'], tripTypes)).toEqual(['Too far for: Long weekend (limit 6 h each way)'])
    expect(tooFarForLines(['break_11'], tripTypes)).toEqual([
      'Too far for: Long weekend (limit 6 h each way)',
      'Too far for: Break, 8+ days (limit 10 h each way)',
    ])
    expect(tooFarForLines(['long_weekend', 'break_8', 'break_11'], tripTypes)).toEqual([])
    expect(tooFarForLines(['break_11'], [{ ...longWeekend, enabled: false }])).toEqual([])
  })

  it('says how far the nearest city is when none qualifies', () => {
    expect(tooFarText(longWeekend, 401)).toBe(
      'Long weekend: too far. By distance alone the trip takes at least about 6 h 41 min each way; the limit is 6 h.',
    )
  })

  it('writes the home airport count as a word', () => {
    expect(homeAirportsText(6)).toBe('six home airports')
    expect(homeAirportsText(1)).toBe('one home airport')
    expect(cheapestOfText(6)).toBe('cheapest of your six home airports')
    expect(cheapestOfText(1)).toBe('cheapest of your one home airport')
    expect(cheapestOfText(12)).toBe('cheapest of your 12 home airports')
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

  it('shows the price, the dates, the deal and the age', () => {
    expect(byTripLine(longWeekend, rek, [reykjavik], settings, NOW)).toBe(
      'Long weekend: $338 · Thu Jun 3 → Sun Jun 6 · −26% vs usual · checked within the last hour',
    )
  })

  it('shows the warming pill for a trip without a deal score', () => {
    expect(byTripLine(break8, lim, [reykjavik], settings, NOW)).toBe(
      'Break, 8+ days: $598 · Fri Mar 5 → Fri Mar 12 · Warming up 2/3 days · checked 2 days ago',
    )
  })

  it('says "no price" while a city qualifies and "too far" when none does', () => {
    expect(byTripLine(longWeekend, null, [reykjavik], settings, NOW)).toBe('Long weekend: no price')
    expect(byTripLine(longWeekend, null, [farther, far], settings, NOW)).toBe(
      'Long weekend: too far. By distance alone the trip takes at least about 12 h 27 min each way; the limit is 6 h.',
    )
  })
})
