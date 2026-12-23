import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import { act, render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { type ComponentProps, useState } from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { Bags, FareOption, FareView, NationBundle, NoDataReason, Scores, TelemetryDoc, TripDetail, TripType } from '../../types/bundles'
import { TIER_LABELS } from '../../lib/colors'
import { DATA_BASE, clearNationCache } from '../../lib/data'
import { SOURCE_LABELS, SOURCE_TITLES, activeTripTypes, warmupText, warmupTitle } from '../../lib/deals'
import { formatAge, formatDateRange, formatMinutes, formatPriceDelta, formatTrip, formatUsd, formatUtc, plural } from '../../lib/format'
import { bagsText, flightDetailsText, flightTimesText, maxStopsText } from '../../lib/tripText'
import { type FoundTrip, WEB_ROOT, loadNation, loadSummary, loadTelemetry, masterIsoCodes, mustFindTrip, nationFiles } from '../../test/fixtures'
import { NationDetail } from './NationDetail'
import { NationPanel } from './NationPanel'

const summary = loadSummary()
const { calendar, settings } = summary
/** The fixed clock of the sample data (src/test/globalSetup.ts); every age counts from it. */
const NOW = Date.parse(summary.generated_at)
const HOUR = 3_600_000
const files = nationFiles()
const KIWI_LINK = 'Open the booking page at Kiwi.com (opens in a new tab)'
const GOOGLE_LINK = 'Open Google Flights for these dates (opens in a new tab)'
const NO_SCORES: Scores = { drop_pct: null, deal_score: null, tier: null, color: null, provisional_value_score: null, provisional_color: null }

/** The texts of §10.7 for the trip rules of the sample data (limits of 6 h, 10 h and 24 h); reasonText adds the end. */
const NO_ITINERARY: Readonly<Record<TripType, string>> = {
  long_weekend: 'The last answer from Kiwi.com had no trip that fits the dates, your departure hours, the home area and the limits of 6 h out and 6 h 45 min back',
  break_8: 'The last answer from Kiwi.com had no trip that fits the dates, your departure hours, the home area and the limits of 10 h out and 10 h 45 min back',
  break_11: 'The last answer from Kiwi.com had no trip that fits the dates, your departure hours, the home area and the limit of 24 h each way',
}
const REASONS: Readonly<Record<Exclude<NoDataReason, 'no_itinerary'>, string>> = {
  lookup_failed: 'The last check of this trip failed. SkyWatch tries again in one of the next scrapes.',
  stale: 'The last check of this trip is more than 7 days old, or its dates have passed, so its result no longer counts.',
  not_checked: 'Not checked yet. SkyWatch gets to every trip within about 3 scrapes.',
}
const COMPARE_TITLES: Readonly<Record<TripType, string>> = {
  long_weekend: 'Compare these dates at Google Flights. It may list flights that SkyWatch leaves out, for example above the limits of 6 h out and 6 h 45 min back.',
  break_8: 'Compare these dates at Google Flights. It may list flights that SkyWatch leaves out, for example above the limits of 10 h out and 10 h 45 min back.',
  break_11: 'Compare these dates at Google Flights. It may list flights that SkyWatch leaves out, for example above the limit of 24 h each way.',
}

function reasonText({ key, trip, no_data_reason: reason, self_transfer: selfTransfer }: TripDetail): string {
  if (reason === null) throw new Error(`${key} has a price`)
  if (reason !== 'no_itinerary') return REASONS[reason]
  return `${NO_ITINERARY[trip]}${selfTransfer ? ', even with a self-transfer' : ''}.`
}

const warmupLabel = (trip: TripDetail) =>
  `Warming up ${Math.min(trip.sample_days, trip.required_days)}/${plural(trip.required_days, 'day')}`

/** The deepest element whose whole text is `text`, also when child elements split it. */
function hasText(text: string) {
  return (_content: string, el: Element | null): boolean =>
    el !== null && el.textContent === text && Array.from(el.children).every((child) => child.textContent !== text)
}

/** A copy of the nation file of `found` with its trip replaced by `change(trip)`. */
function withTrip(found: FoundTrip, change: (trip: TripDetail) => TripDetail): NationBundle {
  const { nation, trip } = found
  return {
    ...nation,
    cities: nation.cities.map((c) => ({ ...c, trips: c.trips.map((t) => (t.key === trip.key ? change(t) : t)) })),
  }
}

/** withTrip for a change of the current fare alone. */
function withFare(found: FoundTrip, change: Partial<FareView>): NationBundle {
  return withTrip(found, (t) => ({ ...t, fare: t.fare && { ...t.fare, ...change } }))
}

function withoutPrice(found: FoundTrip, change: Pick<TripDetail, 'no_data_reason'> & Partial<TripDetail>): NationBundle {
  return withTrip(found, (t) => ({ ...t, status: 'NO_DATA', fare: null, alternatives: [], scores: NO_SCORES, is_best: false, ...change }))
}

function renderDetail(bundle: NationBundle, props: Partial<ComponentProps<typeof NationDetail>> = {}) {
  return render(
    <NationDetail
      nation={bundle.nation}
      bundle={bundle}
      calendar={calendar}
      settings={settings}
      scrapes={3}
      nowMs={NOW}
      focusedCity={null}
      onToggleCity={() => {}}
      {...props}
    />,
  )
}

const tripRow = (trip: TripDetail) => within(screen.getByTestId(`trip-row-${trip.key}`))
/** The lines about the flights of a row, two per direction. */
const flightLines = (trip: TripDetail) => tripRow(trip).queryAllByRole('definition').map((dd) => dd.textContent)
const tripTypeLines = () =>
  within(screen.getByRole('region', { name: 'Best price per trip type' }))
    .getAllByRole('listitem')
    .map((li) => li.textContent)

/** What every trip row shows for its status (§10.7): how often each text that depends on the status occurs. */
function expectTripRow(trip: TripDetail): void {
  const row = tripRow(trip)
  const { fare, status, is_best: isBest } = trip
  const count = (text: string | RegExp | null) => (text === null ? 0 : row.queryAllByText(text).length)
  const priced = fare === null ? 0 : 1
  expect(row.getByRole('heading', { level: 4, name: trip.label })).toBeInTheDocument()
  const google = row.queryByRole('link', { name: GOOGLE_LINK })
  expect(google?.getAttribute('href') ?? null).toBe(fare?.google_flights_link ?? null)
  expect(google?.getAttribute('title') ?? null).toBe(fare && COMPARE_TITLES[trip.trip])
  expect(flightLines(trip)).toEqual(fare ? [fare.outbound, fare.inbound].flatMap((f) => [flightTimesText(f), flightDetailsText(f)]) : [])
  expect(row.queryByText(/ included$/)?.textContent ?? null).toBe(fare?.bags ? bagsText(fare.bags) : null)
  expect(row.queryAllByRole('listitem').map((li) => li.textContent)).toEqual(
    trip.alternatives.map(
      (a) => `${formatUsd(a.price_usd)} · ${formatDateRange(a.depart_date, a.return_date)} · from ${a.origin} · ${maxStopsText(a.stops)}`,
    ),
  )
  expect(screen.getByTestId(`trip-row-${trip.key}`).textContent).not.toMatch(/undefined|null|NaN|n\/a/)
  expect({
    price: count(fare && formatUsd(fare.price_usd)),
    meaning: count(fare && `from ${fare.outbound.from}, cheapest of your six home airports`),
    dates: count(fare && formatTrip(fare.depart_date, fare.return_date, fare.days)),
    checked: count(fare && `Checked ${formatAge(fare.observed_at, NOW)}`),
    selfTransfer: count('Self-transfer possible'),
    deal: count(/ vs usual$/),
    tier: count(trip.scores.tier && TIER_LABELS[trip.scores.tier]),
    warming: count(warmupLabel(trip)),
    bestDeal: count('Best deal'),
    lowestPrice: count('Lowest price'),
    noPrice: count('No price'),
    reason: count(trip.no_data_reason && reasonText(trip)),
    lastChecked: count(/^Last answer /),
  }).toEqual({
    price: priced,
    meaning: priced,
    dates: priced,
    checked: priced,
    selfTransfer: trip.self_transfer ? priced : 0,
    deal: status === 'VERIFIED' ? 1 : 0,
    tier: status === 'VERIFIED' ? 1 : 0,
    warming: status === 'WARMING_UP' ? 1 : 0,
    bestDeal: isBest && status === 'VERIFIED' ? 1 : 0,
    lowestPrice: isBest && status !== 'VERIFIED' ? 1 : 0,
    noPrice: 1 - priced,
    reason: 1 - priced,
    lastChecked: fare === null && trip.checked_at !== null ? 1 : 0,
  })
}

describe('nation files of the sample data', () => {
  it('has one file per catalog nation, named by its ISO code', () => {
    expect(files.map((f) => f.replace(/\.json$/, '')).sort()).toEqual([...masterIsoCodes()].sort())
    expect(files).toHaveLength(summary.nations.length)
  })
})

describe.each(files)('the drill-down of %s', (file) => {
  let errorSpy: ReturnType<typeof vi.spyOn>
  beforeEach(() => {
    errorSpy = vi.spyOn(console, 'error')
  })
  afterEach(() => {
    errorSpy.mockRestore()
  })

  it('shows the header, every city and one trip row per trip in slot order', () => {
    const bundle = loadNation(file)
    const { nation } = bundle
    expect(file).toBe(`${nation.iso2}.json`)
    renderDetail(bundle)

    const root = within(screen.getByTestId(`nation-detail-${nation.iso2}`))
    expect(root.getByRole('heading', { level: 2, name: nation.name })).toBeInTheDocument()
    expect(tripTypeLines().map((line) => line?.split(':')[0])).toEqual(activeTripTypes(calendar).map((t) => t.label))
    expect(root.getAllByTestId(/^city-card-/)).toHaveLength(bundle.cities.length)
    for (const city of bundle.cities) {
      const card = within(screen.getByTestId(`city-card-${city.code}`))
      expect(card.queryAllByTestId(/^trip-row-/).map((row) => row.dataset.testid)).toEqual(city.trips.map((t) => `trip-row-${t.key}`))
      for (const trip of city.trips) expectTripRow(trip)
    }
    expect(root.queryAllByText(hasText(`Gateway: ${nation.gateway_note}`))).toHaveLength(nation.is_gateway && nation.gateway_note ? 1 : 0)
    expect(errorSpy).not.toHaveBeenCalled()
  })
})

/** A long weekend in Reykjavik with something to show in every part of its row. */
const full: FoundTrip = (() => {
  const found = mustFindTrip('long weekend in Reykjavik', (t) => t.key === 'REK:long_weekend')
  const fare: FareView = {
    price_usd: 460,
    depart_date: '2027-06-03',
    return_date: '2027-06-06',
    days: 4,
    outbound: { from: 'JFK', to: 'KEF', departs: '2027-06-03T23:10', arrives: '2027-06-04T08:55', minutes: 345, stops: [], airlines: ['Icelandair'] },
    inbound: { from: 'KEF', to: 'EWR', departs: '2027-06-06T17:00', arrives: '2027-06-06T19:40', minutes: 400, stops: ['BOS'], airlines: ['Delta Air Lines', 'JetBlue'] },
    bags: { personal_item: 1, cabin_bag: 1, checked_bag: 2 },
    source: 'kiwi',
    observed_at: new Date(NOW - 2 * HOUR).toISOString(),
    booking_link: 'https://kiwi.com/u/trip',
    google_flights_link: 'https://www.google.com/travel/flights?tfs=trip',
  }
  const option = { days: 4, origin: 'EWR', stops: 0, booking_link: null } as const
  const alternatives: FareOption[] = [
    { ...option, price_usd: 498, depart_date: '2027-06-10', return_date: '2027-06-13', booking_link: 'https://kiwi.com/u/june-10' },
    { ...option, price_usd: 531, depart_date: '2027-06-17', return_date: '2027-06-20', origin: 'IAD', stops: 1 },
    { ...option, price_usd: 1240, depart_date: '2027-07-01', return_date: '2027-07-04', origin: 'PHL', stops: 2 },
  ]
  const trip: TripDetail = {
    ...found.trip,
    status: 'VERIFIED',
    fare,
    alternatives,
    baseline: { median: 621, p25: 590, min: 540, max: 700, sample_days: 9 },
    sample_days: 9,
    scores: { drop_pct: 25.9, deal_score: 82.4, tier: 'GREAT_DEAL', color: '#35E07D', provisional_value_score: 70, provisional_color: '#A0D830' },
    is_best: true,
    sparkline: { start: '2026-12-05', values: [640, null, 621, 460] },
    self_transfer: true,
  }
  return { ...found, nation: withTrip(found, () => trip), trip }
})()

describe('a trip row with a price', () => {
  it('shows its parts from top to bottom', () => {
    renderDetail(full.nation)
    const parts = Array.from(screen.getByTestId('trip-row-REK:long_weekend').children, (part) => part.textContent)
    expect(parts).toEqual([
      'Long weekendBest deal−26% vs usualGreat deal',
      '$460from JFK, cheapest of your six home airports',
      'Thu Jun 3 → Sun Jun 6 · 4 days',
      'OutThu Jun 3, JFK 11:10 PM → KEF 8:55 AM +15 h 45 min · nonstop · Icelandair' +
        'BackSun Jun 6, KEF 5:00 PM → EWR 7:40 PM6 h 40 min · 1 stop (BOS) · Delta Air Lines, JetBlue',
      'Personal item, cabin bag and 2 checked bags included',
      'Checked 2 hours agoSelf-transfer possible',
      'Kiwi.comGoogle Flights',
      expect.stringMatching(/^Usually \$621 \(median of 9 days\)/),
      'Other dates$498 · Thu Jun 10 → Sun Jun 13 · from EWR · nonstop' +
        '$531 · Thu Jun 17 → Sun Jun 20 · from IAD · up to 1 stop$1,240 · Thu Jul 1 → Sun Jul 4 · from PHL · up to 2 stops',
    ])
  })

  it('explains the dates, the age, the deal and the self-transfer in titles', () => {
    renderDetail(full.nation)
    const row = tripRow(full.trip)
    expect(row.getByText('Thu Jun 3 → Sun Jun 6 · 4 days')).toHaveAttribute(
      'title',
      'The day you leave home and the day you are back home. Thu Jun 3, 2027 to Sun Jun 6, 2027',
    )
    expect(row.getByText('Checked 2 hours ago')).toHaveAttribute('title', formatUtc(full.trip.fare?.observed_at))
    expect(row.getByText('−26% vs usual')).toHaveAttribute('title', '25.9% below the usual price of $621')
    expect(row.getByText('Great deal')).toHaveStyle({ color: '#35E07D' })
    expect(row.getByText('Self-transfer possible')).toHaveAttribute(
      'title',
      'On the way you may have to collect your bags, change the airport and check in again. If you miss a flight, the next one does not wait for you.',
    )
    expect(row.getByText('Thu Jun 10 → Sun Jun 13', { exact: false })).toHaveAttribute('title', 'Thu Jun 10, 2027 to Sun Jun 13, 2027')
    expect(row.getByRole('img', { name: 'Long weekend in Reykjavik: daily lowest price over 4 days, usually $621, now $460' })).toBeInTheDocument()
  })

  it('gives each direction the day of its own take-off and the days its landing is off', () => {
    const far = mustFindTrip('11-day trip with a price', (t) => t.trip === 'break_11' && t.fare !== null)
    const airlines = ['Fiji Airways']
    const { unmount } = renderDetail(
      withFare(far, {
        depart_date: '2027-03-04',
        return_date: '2027-03-14',
        outbound: { from: 'JFK', to: 'APW', departs: '2027-03-04T21:00', arrives: '2027-03-06T07:45', minutes: 1005, stops: ['LAX', 'NAN'], airlines },
        inbound: { from: 'APW', to: 'EWR', departs: '2027-03-13T22:15', arrives: '2027-03-14T04:40', minutes: 1405, stops: ['NAN', 'LGW/LHR'], airlines },
      }),
    )
    expect(flightLines(far.trip)).toEqual([
      'Thu Mar 4, JFK 9:00 PM → APW 7:45 AM +2',
      '16 h 45 min · 2 stops (LAX, NAN) · Fiji Airways',
      'Sat Mar 13, APW 10:15 PM → EWR 4:40 AM +1',
      '23 h 25 min · 2 stops (NAN, LGW/LHR) · Fiji Airways',
    ])
    unmount()

    // Eastward across the date line the landing is a calendar day before the take-off.
    const inbound = { from: 'APW', to: 'EWR', departs: '2027-03-13T01:05', arrives: '2027-03-12T22:40', minutes: 935, stops: ['HNL'], airlines: [] }
    renderDetail(withFare(far, { inbound }))
    expect(flightLines(far.trip).slice(2)).toEqual(['Sat Mar 13, APW 1:05 AM → EWR 10:40 PM −1', '15 h 35 min · 1 stop (HNL)'])
  })

  it('names the two directions, and never breaks the line with the times', () => {
    renderDetail(full.nation)
    const row = tripRow(full.trip)
    expect(row.getAllByRole('term').map((dt) => dt.textContent)).toEqual(['Out', 'Back'])
    expect(row.getAllByRole('definition').map((dd) => dd.classList.contains('whitespace-nowrap'))).toEqual([true, false, true, false])
  })

  it.each<[Bags | null, string | null]>([
    [{ personal_item: 1, cabin_bag: 0, checked_bag: 0 }, 'Personal item included'],
    [{ personal_item: 1, cabin_bag: 1, checked_bag: 0 }, 'Personal item and cabin bag included'],
    [{ personal_item: 0, cabin_bag: 0, checked_bag: 0 }, 'No bags included'],
    [null, null],
  ])('says which bags are included: %o', (bags, text) => {
    renderDetail(withFare(full, { bags }))
    expect(tripRow(full.trip).queryByText(/ included$/)?.textContent ?? null).toBe(text)
  })

  it('links to the booking page at Kiwi.com and, to compare, to Google Flights', () => {
    renderDetail(full.nation)
    const row = tripRow(full.trip)
    const kiwi = row.getByRole('link', { name: KIWI_LINK })
    const google = row.getByRole('link', { name: GOOGLE_LINK })
    expect(kiwi).toHaveTextContent('Kiwi.com')
    expect(kiwi).toHaveAttribute('href', 'https://kiwi.com/u/trip')
    expect(google).toHaveTextContent('Google Flights')
    expect(google).toHaveAttribute('href', 'https://www.google.com/travel/flights?tfs=trip')
    expect(google).toHaveAttribute('title', COMPARE_TITLES.long_weekend)
    for (const link of row.getAllByRole('link')) {
      expect(link).toHaveAttribute('target', '_blank')
      expect(link).toHaveAttribute('rel', 'noopener noreferrer')
    }
  })

  it('leaves the Kiwi.com link out when the price has no booking page', () => {
    renderDetail(withFare(full, { booking_link: null }))
    const row = tripRow(full.trip)
    expect(row.queryByRole('link', { name: KIWI_LINK })).toBeNull()
    expect(row.queryByText('Kiwi.com')).toBeNull()
    expect(row.getByRole('link', { name: GOOGLE_LINK })).toBeInTheDocument()
  })

  it('links the price of another date to its booking page, and shows plain text without one', () => {
    renderDetail(full.nation)
    const [linked, ...plain] = tripRow(full.trip).getAllByRole('listitem')
    const link = within(linked).getByRole('link', { name: '$498, open the booking page at Kiwi.com (opens in a new tab)' })
    expect(link).toHaveTextContent('$498')
    expect(link).toHaveAttribute('href', 'https://kiwi.com/u/june-10')
    expect(plain.map((li) => within(li).queryAllByRole('link').length)).toEqual([0, 0])
  })

  it('shows a WARMING_UP trip with the warming pill, no deal pill and its first day of history', () => {
    const { nation, trip } = mustFindTrip('WARMING_UP trip with one day of history', (t) => t.status === 'WARMING_UP' && t.sample_days === 1)
    renderDetail(nation)
    const row = tripRow(trip)
    expect(row.getByText(`Warming up 1/${plural(trip.required_days, 'day')}`)).toHaveAttribute('title', warmupTitle(trip.required_days))
    expect(row.queryByText(/ vs usual$/)).toBeNull()
    expect(row.getByText(`Usually ${formatUsd(trip.baseline?.median)} (median of 1 day)`)).toBeInTheDocument()
    expect(row.getByRole('link', { name: GOOGLE_LINK })).toBeInTheDocument()
  })

  it('badges the city best: "Best deal" when VERIFIED, else "Lowest price"', () => {
    const best = mustFindTrip('VERIFIED city best', (t) => t.is_best && t.status === 'VERIFIED')
    const { unmount } = renderDetail(best.nation)
    expect(tripRow(best.trip).getByText('Best deal')).toBeInTheDocument()
    for (const other of best.city.trips.filter((t) => !t.is_best)) {
      expect(tripRow(other).queryByText('Best deal')).toBeNull()
      expect(tripRow(other).queryByText('Lowest price')).toBeNull()
    }
    unmount()

    const lowest = mustFindTrip('WARMING_UP city best', (t) => t.is_best && t.status === 'WARMING_UP')
    renderDetail(lowest.nation)
    expect(tripRow(lowest.trip).getByText('Lowest price')).toBeInTheDocument()
    expect(tripRow(lowest.trip).queryByText('Best deal')).toBeNull()
  })

  it('names a demo or mock price, and adds no tag to a price from Kiwi.com', () => {
    const sources = ['demo', 'mock', 'kiwi'] as const
    for (const source of sources) {
      const { unmount } = renderDetail(withFare(full, { source, booking_link: null }))
      const tags = sources.flatMap((s) => tripRow(full.trip).queryAllByText(SOURCE_LABELS[s]))
      expect(tags.map((tag) => [tag.textContent, tag.title])).toEqual(source === 'kiwi' ? [] : [[SOURCE_LABELS[source], SOURCE_TITLES[source]]])
      unmount()
    }
  })

  it('says "No price history yet" for a price without a sparkline', () => {
    renderDetail(withTrip(full, (t) => ({ ...t, baseline: null, sparkline: null })))
    expect(tripRow(full.trip).getByText('No price history yet')).toBeInTheDocument()
    expect(tripRow(full.trip).queryByText(/^Usually /)).toBeNull()
  })

  it('shows the usual price alone while only one day has a price', () => {
    renderDetail(withTrip(full, (t) => ({ ...t, sample_days: 1, sparkline: { start: '2026-12-05', values: [null, 640] } })))
    expect(tripRow(full.trip).getByText(/^Usually .* \(median of 1 day\)$/)).toBeInTheDocument()
    expect(tripRow(full.trip).queryByText('No price history yet')).toBeNull()
    expect(tripRow(full.trip).queryByRole('img')).toBeNull()
  })
})

const pricedDays = (t: TripDetail) => t.sparkline?.values.filter((v) => v !== null).length ?? 0

describe('a trip row without a price', () => {
  it.each(['no_itinerary', 'lookup_failed', 'stale', 'not_checked'] as const)('shows the sentence for %s and no link', (reason) => {
    const { nation, trip } = mustFindTrip(`trip with the reason ${reason}`, (t) => t.no_data_reason === reason)
    renderDetail(nation)
    const row = tripRow(trip)
    expect(row.getByText('No price')).toBeInTheDocument()
    expect(row.getByText(reasonText(trip))).toBeInTheDocument()
    expect(row.queryByRole('link')).toBeNull()
    expect(row.queryByText(/cheapest of your six home airports/)).toBeNull()
    const lastChecked = row.queryByText(/^Last answer /)
    const checkedAt = trip.checked_at
    expect(lastChecked?.textContent ?? null).toBe(checkedAt === null ? null : `Last answer ${formatAge(checkedAt, NOW)}`)
    expect(lastChecked?.getAttribute('title') ?? null).toBe(checkedAt === null ? null : formatUtc(checkedAt))
  })

  it.each(['long_weekend', 'break_8', 'break_11'] as const)('names the rules that no trip of a %s fits, with and without a self-transfer', (type) => {
    const found = mustFindTrip(`${type} trip`, (t) => t.trip === type)
    for (const self_transfer of [false, true]) {
      const change = { no_data_reason: 'no_itinerary', checked_at: new Date(NOW - 50 * HOUR).toISOString(), self_transfer } as const
      const { unmount } = renderDetail(withoutPrice(found, change))
      const row = tripRow(found.trip)
      expect(row.getByText(reasonText({ ...found.trip, ...change }))).toBeInTheDocument()
      expect(row.getByText('Last answer 2 days ago')).toBeInTheDocument()
      expect(row.queryByText('Self-transfer possible')).toBeNull()
      unmount()
    }
  })

  it('counts the scrapes until a trip is checked', () => {
    const bundle = withoutPrice(full, { no_data_reason: 'not_checked', checked_at: null })
    const { unmount } = renderDetail(bundle, { scrapes: 1 })
    expect(tripRow(full.trip).getByText('Not checked yet. SkyWatch gets to every trip within about 1 scrape.')).toBeInTheDocument()
    unmount()
    renderDetail(bundle, { scrapes: 4 })
    expect(tripRow(full.trip).getByText('Not checked yet. SkyWatch gets to every trip within about 4 scrapes.')).toBeInTheDocument()
  })

  it('shows the usual price and the sparkline of earlier prices, and no empty sparkline', () => {
    const history = mustFindTrip('trip without a price with history', (t) => t.fare === null && t.baseline !== null && pricedDays(t) > 1)
    const { trip, city } = history
    const median = trip.baseline?.median
    const { unmount } = renderDetail(history.nation)
    const row = tripRow(trip)
    expect(row.getByText(`Usually ${formatUsd(median)} (median of ${plural(trip.sample_days, 'day')})`)).toBeInTheDocument()
    const days = plural(trip.sparkline?.values.length ?? 0, 'day')
    expect(row.getByRole('img', { name: `${trip.label} in ${city.name}: daily lowest price over ${days}, usually ${formatUsd(median)}` })).toBeInTheDocument()
    unmount()

    // One earlier day is no history: the usual price stands alone.
    const { unmount: unmountOne } = renderDetail(withoutPrice(history, { no_data_reason: 'no_itinerary', sparkline: { start: '2026-12-05', values: [null, 640] } }))
    expect(tripRow(trip).getByText(/^Usually /)).toBeInTheDocument()
    expect(tripRow(trip).queryByRole('img')).toBeNull()
    expect(tripRow(trip).queryByText('No price history yet')).toBeNull()
    unmountOne()

    const bare = mustFindTrip('trip without a price or history', (t) => t.fare === null && t.baseline === null && t.sparkline === null)
    renderDetail(bare.nation)
    expect(tripRow(bare.trip).queryByText(/^Usually /)).toBeNull()
    expect(tripRow(bare.trip).queryByText('No price history yet')).toBeNull()
    expect(tripRow(bare.trip).queryByRole('img')).toBeNull()
  })
})

describe('a city card', () => {
  it('shows the airports, the distance, the shortest way and the trip types of Reykjavik', () => {
    renderDetail(loadNation('IS.json'))
    const card = within(screen.getByTestId('city-card-REK'))
    expect(card.getByRole('heading', { level: 3, name: 'Reykjavik (REK)' })).toBeInTheDocument()
    expect(card.getByText(hasText('Airports: KEF, RKV'))).toBeInTheDocument()
    expect(
      card.getByText('4,199 km from the nearest home airport · at least about 5 h 4 min each way, estimated from the distance'),
    ).toBeInTheDocument()
    expect(card.getByText('Looked for: Long weekend · Break, 8+ days · Break, 11+ days')).toBeInTheDocument()
    expect(card.queryByText(/^Too far for:/)).toBeNull()
  })

  it('names each trip type a city is too far for, with its limit', () => {
    const nation = summary.globe.points.find((p) => p.eligible.length === 1 && p.eligible[0] === 'break_11')
    if (!nation) throw new Error('the sample data has no city eligible only for the 11-day break')
    renderDetail(loadNation(`${nation.iso2}.json`))
    const card = within(screen.getByTestId(`city-card-${nation.city}`))
    expect(card.getByText('Looked for: Break, 11+ days')).toBeInTheDocument()
    expect(card.getAllByText(/^Too far for:/).map((p) => p.textContent)).toEqual([
      'Too far for: Long weekend (limit 6 h each way)',
      'Too far for: Break, 8+ days (limit 10 h each way)',
    ])
  })

  it('says so when no trip type the city qualifies for is open', () => {
    const iceland = loadNation('IS.json')
    renderDetail({ ...iceland, cities: iceland.cities.map((c) => ({ ...c, trips: [], status: 'NO_DATA', best: null })) })
    const card = within(screen.getByTestId('city-card-REK'))
    expect(card.getByText('No trip type this city qualifies for is open right now.')).toBeInTheDocument()
    expect(card.queryAllByTestId(/^trip-row-/)).toHaveLength(0)
  })

  it('flips "Show on globe" and reports the city', async () => {
    const user = userEvent.setup()
    const iceland = loadNation('IS.json')
    const toggled: string[] = []
    function Harness() {
      const [focused, setFocused] = useState<string | null>(null)
      const onToggleCity = (code: string) => {
        toggled.push(code)
        setFocused((current) => (current === code ? null : code))
      }
      return (
        <NationDetail
          nation={iceland.nation}
          bundle={iceland}
          calendar={calendar}
          settings={settings}
          scrapes={3}
          nowMs={NOW}
          focusedCity={focused}
          onToggleCity={onToggleCity}
        />
      )
    }
    render(<Harness />)
    const toggle = screen.getByRole('button', { name: 'Show on globe' })
    // Below 1280 px the panel covers the globe, so the button shows only from there.
    expect(toggle).toHaveClass('hidden', 'xl:inline-flex')
    expect(toggle).toHaveAttribute('aria-pressed', 'false')
    await user.click(toggle)
    expect(toggle).toHaveAttribute('aria-pressed', 'true')
    await user.click(toggle)
    expect(toggle).toHaveAttribute('aria-pressed', 'false')
    expect(toggled).toEqual(['REK', 'REK'])
  })

  it.each(['MC', 'AD', 'LI', 'SM'])('shows the gateway notes of %s', (iso) => {
    const bundle = loadNation(`${iso}.json`)
    const { nation } = bundle
    expect(nation.is_gateway).toBe(true)
    renderDetail(bundle)
    expect(screen.getByText(hasText(`Gateway: ${nation.gateway_note}`))).toBeInTheDocument()
    for (const city of bundle.cities.filter((c) => c.is_gateway)) {
      expect(within(screen.getByTestId(`city-card-${city.code}`)).getByText(city.gateway_note ?? '')).toBeInTheDocument()
    }
  })
})

describe('the nation header', () => {
  it('shows the region, the continent, the coverage pill and the trips with a price', () => {
    const iceland = loadNation('IS.json')
    const { nation } = iceland
    const pills: Record<string, string> = { LIVE: 'Deal scores', WARMING_UP: 'Warming up', NO_DATA: 'No price' }
    for (const coverage of ['LIVE', 'WARMING_UP', 'NO_DATA'] as const) {
      const { unmount } = renderDetail({ ...iceland, nation: { ...nation, coverage } })
      expect(screen.getByText('Europe')).toBeInTheDocument()
      expect(screen.getByText(pills[coverage])).toBeInTheDocument()
      expect(screen.getByText(hasText(`Trips with a price ${nation.trips_with_fares} of ${nation.trips_total}`))).toBeInTheDocument()
      unmount()
    }
  })

  it('names the continent only when the region is another word', () => {
    const peru = loadNation('PE.json')
    renderDetail(peru)
    expect(screen.getByText('South America · Americas')).toBeInTheDocument()
  })

  it('marks a restricted nation, with its note when it has one', () => {
    const iceland = loadNation('IS.json')
    const note = 'Entry needs a permit arranged in advance.'
    const withNote = renderDetail({ ...iceland, nation: { ...iceland.nation, restricted: true, restriction_note: note } })
    expect(screen.getByText(hasText(`Restricted: ${note}`))).toBeInTheDocument()
    withNote.unmount()
    const withoutNote = renderDetail({ ...iceland, nation: { ...iceland.nation, restricted: true, restriction_note: null } })
    expect(screen.getByText('Restricted.')).toBeInTheDocument()
    withoutNote.unmount()
    renderDetail(iceland)
    expect(screen.queryByText(/^Restricted/)).toBeNull()
  })

  it('gives the best price of each trip type with its dates, deal and age', () => {
    const iceland = loadNation('IS.json')
    renderDetail(iceland)
    expect(tripTypeLines()).toEqual(
      activeTripTypes(calendar).map(({ trip, label }) => {
        const ref = iceland.nation.by_trip[trip]
        if (!ref) throw new Error(`Iceland has no ${trip} price in the sample data`)
        const { drop_pct: dropPct } = ref.scores
        const deal = dropPct === null ? warmupText(ref.sample_days, settings.min_baseline_days) : `${formatPriceDelta(dropPct)} vs usual`
        const dates = formatDateRange(ref.depart_date, ref.return_date)
        return `${label}: ${formatUsd(ref.price_usd)} · ${dates} · ${deal} · checked ${formatAge(ref.observed_at, NOW)}`
      }),
    )
  })

  it('says "no price" for an eligible trip type without a price', () => {
    const nation = summary.nations.find((n) => n.by_trip.long_weekend === null && summary.globe.points.some((p) => p.iso2 === n.iso2 && p.eligible.includes('long_weekend')))
    if (!nation) throw new Error('the sample data has no nation within reach of a long weekend without its price')
    renderDetail(loadNation(`${nation.iso2}.json`))
    expect(tripTypeLines()).toContain('Long weekend: no price')
  })

  it('says how long the shortest way takes when no city is close enough', () => {
    const point = summary.globe.points.find((p) => !p.eligible.includes('long_weekend'))
    if (!point) throw new Error('the sample data has no city too far for a long weekend')
    const bundle = loadNation(`${point.iso2}.json`)
    const shortest = formatMinutes(Math.min(...bundle.cities.map((c) => c.min_travel_minutes)))
    renderDetail(bundle)
    expect(tripTypeLines()).toContain(
      `Long weekend: too far. By distance alone the trip takes at least about ${shortest} each way; the limit is 6 h.`,
    )
  })

  it('has one line per trip type with an active slot, and none while the nation file loads', () => {
    const iceland = loadNation('IS.json')
    const withoutLongWeekend = { ...calendar, slots: calendar.slots.filter((s) => s.trip !== 'long_weekend') }
    const { unmount } = renderDetail(iceland, { calendar: withoutLongWeekend })
    expect(tripTypeLines().map((line) => line?.split(':')[0])).toEqual(['Break, 8+ days', 'Break, 11+ days'])
    unmount()

    const second = renderDetail(iceland, { calendar: { ...calendar, slots: [] } })
    expect(screen.queryByRole('region', { name: 'Best price per trip type' })).toBeNull()
    second.unmount()

    renderDetail(iceland, { bundle: null, status: <p>Waiting for the file</p> })
    expect(screen.getByRole('heading', { level: 2, name: 'Iceland' })).toBeInTheDocument()
    expect(screen.getByText('Waiting for the file')).toBeInTheDocument()
    expect(screen.queryByRole('region', { name: 'Best price per trip type' })).toBeNull()
    expect(screen.queryAllByTestId(/^city-card-/)).toHaveLength(0)
  })
})

describe('the nation panel', () => {
  const iceland = loadNation('IS.json')
  const reply = (status: number, body?: unknown) =>
    ({ ok: status >= 200 && status < 300, status, json: async () => body }) as unknown as Response

  /** Stub fetch with one reply per request, in order (the last one repeats); returns the mock. */
  function stubFetch(...replies: Response[]) {
    let sent = 0
    const mock = vi.fn<typeof fetch>(async () => replies[Math.min(sent++, replies.length - 1)])
    vi.stubGlobal('fetch', mock)
    return mock
  }

  function renderPanel(props: Partial<ComponentProps<typeof NationPanel>> = {}) {
    return render(
      <NationPanel
        iso2="IS"
        focusedCity={null}
        summary={summary}
        telemetry={loadTelemetry()}
        onClose={() => {}}
        onToggleCity={() => {}}
        {...props}
      />,
    )
  }

  beforeEach(() => {
    // The clock of the panel runs on Date and setInterval. The other timers stay real for user-event and findBy.
    vi.useFakeTimers({ now: NOW, toFake: ['Date', 'setInterval', 'clearInterval'] })
  })
  afterEach(() => {
    vi.useRealTimers()
    vi.unstubAllGlobals()
    clearNationCache()
  })

  it('shows "Loading {Nation}…" under the header while the file loads, then the cities', async () => {
    let answer: (response: Response) => void = () => {}
    const mock = vi.fn<typeof fetch>(() => new Promise<Response>((resolve) => (answer = resolve)))
    vi.stubGlobal('fetch', mock)
    renderPanel()
    expect(screen.getByRole('heading', { level: 2, name: 'Iceland' })).toBeInTheDocument()
    expect(screen.getByText('Loading Iceland…')).toBeInTheDocument()
    const url = String(mock.mock.calls[0][0])
    expect(url.startsWith(`${DATA_BASE}nations/IS.json`)).toBe(true)
    expect(url).toContain(encodeURIComponent(summary.generated_at))
    answer(reply(200, iceland))
    expect(await screen.findByTestId('city-card-REK')).toBeInTheDocument()
    expect(screen.queryByText('Loading Iceland…')).toBeNull()
    expect(screen.getAllByTestId(/^trip-row-/)).toHaveLength(iceland.cities[0].trips.length)
    const priced = iceland.cities[0].trips.find((t) => t.fare !== null)
    if (!priced?.fare) throw new Error('Reykjavik has no price in the sample data')
    expect(tripRow(priced).getByText(`Checked ${formatAge(priced.fare.observed_at, NOW)}`)).toBeInTheDocument()
  })

  it('lets the ages tick', async () => {
    const checked = new Date(NOW - HOUR / 2).toISOString()
    const { trip } = mustFindTrip('second trip of Reykjavik', (t, city) => city.code === 'REK' && city.trips[1].key === t.key)
    const priced = withFare(full, { observed_at: checked })
    stubFetch(reply(200, withoutPrice({ ...full, nation: priced, trip }, { no_data_reason: 'no_itinerary', checked_at: checked })))
    renderPanel()
    await screen.findByTestId('city-card-REK')
    const line = iceland.nation.by_trip.long_weekend
    expect(tripRow(full.trip).getByText('Checked within the last hour')).toBeInTheDocument()
    expect(tripRow(trip).getByText('Last answer within the last hour')).toBeInTheDocument()
    expect(tripTypeLines()[0]).toMatch(new RegExp(`checked ${formatAge(line?.observed_at, NOW)}$`))
    act(() => {
      vi.advanceTimersByTime(48 * HOUR)
    })
    expect(tripRow(full.trip).getByText('Checked 2 days ago')).toBeInTheDocument()
    expect(tripRow(trip).getByText('Last answer 2 days ago')).toBeInTheDocument()
    expect(tripTypeLines()[0]).toMatch(new RegExp(`checked ${formatAge(line?.observed_at, NOW + 48 * HOUR)}$`))
  })

  it.each([
    { newest: { attempted: 150, trips_checked: 50 }, scrapes: '6 scrapes' },
    { newest: { attempted: 10, trips_checked: 50 }, scrapes: '1 scrape' },
    // Without telemetry a trip is taken to need two searches.
    { newest: null, scrapes: '4 scrapes' },
  ])('gets to 100 trips within $scrapes of 50 searches after a run of $newest', async ({ newest, scrapes }) => {
    const telemetry = loadTelemetry()
    const doc: TelemetryDoc | null = newest && { ...telemetry, lookups: { ...telemetry.lookups, ...newest } }
    const small = { ...summary, stats: { ...summary.stats, trips_total: 100 }, settings: { ...settings, searches_per_scrape: 50 } }
    stubFetch(reply(200, withoutPrice(full, { no_data_reason: 'not_checked', checked_at: null })))
    renderPanel({ summary: small, telemetry: doc })
    expect(await screen.findByText(`Not checked yet. SkyWatch gets to every trip within about ${scrapes}.`)).toBeInTheDocument()
  })

  it('says that there is no data file yet when the file answers 404', async () => {
    stubFetch(reply(404))
    renderPanel()
    expect(await screen.findByText('There is no data file for Iceland yet.')).toBeInTheDocument()
    expect(screen.queryAllByTestId(/^city-card-/)).toHaveLength(0)
  })

  it('shows "Data is being upgraded" for a nation file with schema_version 1, and checks again', async () => {
    const user = userEvent.setup()
    const mock = stubFetch(reply(200, { ...iceland, schema_version: 1 }))
    renderPanel()
    expect(await screen.findByText('Data is being upgraded')).toBeInTheDocument()
    expect(screen.getByText(/older format than this dashboard reads/)).toBeInTheDocument()
    expect(screen.queryAllByTestId(/^city-card-/)).toHaveLength(0)
    expect(screen.queryAllByTestId(/^trip-row-/)).toHaveLength(0)
    await user.click(screen.getByRole('button', { name: 'Check now' }))
    expect(await screen.findByText('Data is being upgraded')).toBeInTheDocument()
    expect(mock).toHaveBeenCalledTimes(2)
  })

  it('shows the error and "Try again" for another failure, and loads the file on a retry', async () => {
    const user = userEvent.setup()
    stubFetch(reply(500), reply(200, iceland))
    renderPanel()
    expect(await screen.findByText('Could not load Iceland.')).toBeInTheDocument()
    expect(screen.getByText('Loading nations/IS.json failed with HTTP 500')).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: 'Try again' }))
    expect(await screen.findByTestId('city-card-REK')).toBeInTheDocument()
    expect(screen.queryByText('Could not load Iceland.')).toBeNull()
  })

  it('sends no request for an unknown nation code', () => {
    const mock = stubFetch(reply(404))
    renderPanel({ iso2: 'XX' })
    expect(screen.getByRole('heading', { level: 2, name: 'Unknown nation code' })).toBeInTheDocument()
    expect(mock).not.toHaveBeenCalled()
  })

  it('closes with the close button', async () => {
    const user = userEvent.setup()
    stubFetch(reply(200, iceland))
    const onClose = vi.fn<() => void>()
    renderPanel({ onClose })
    await screen.findByTestId('city-card-REK')
    await user.click(screen.getByRole('button', { name: 'Close nation details (Esc)' }))
    expect(onClose).toHaveBeenCalledTimes(1)
  })
})

describe('the layout of a trip row', () => {
  const css = readFileSync(join(WEB_ROOT, 'src', 'index.css'), 'utf8')
  const phone = css.slice(css.indexOf('.trip-row {'), css.indexOf('@container nation'))
  const wide = css.slice(css.indexOf('@container nation'), css.indexOf('/* react-globe.gl tooltip'))
  const areas = [...(/grid-template-areas:([^;]+);/.exec(wide)?.[1] ?? '').matchAll(/'([^']+)'/g)].map((m) => m[1].split(' '))

  it('has one column on a phone, so the links stand below the age', () => {
    expect(phone).toMatch(/^\.trip-row \{\s*display: grid;\s*grid-template-columns: minmax\(0, 1fr\);\s*\}/)
    expect(phone).not.toContain('grid-area')
  })

  it('gives every part its place in a wide panel, and the flights the whole width', () => {
    renderDetail(full.nation)
    const row = screen.getByTestId('trip-row-REK:long_weekend')
    const parts = Array.from(row.children, (part) => /trip-(\w+)/.exec(part.className)?.[1])
    expect(parts).not.toContain(undefined)
    for (const part of [...parts, 'reason']) {
      expect(areas.flat()).toContain(part)
      expect(wide).toMatch(new RegExp(`\\.trip-${part} \\{\\s*grid-area: ${part};`))
    }
    expect(areas).toContainEqual(['flights', 'flights'])
  })
})
