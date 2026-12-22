import { act, render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { useState } from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { NationSummary, TripRef } from '../../types/bundles'
import { loadSummary, masterIsoCodes } from '../../test/fixtures'
import { activeTripTypes, isDeal, warmupText, warmupTitle } from '../../lib/deals'
import { DEFAULT_QUERY, type DirectoryQuery } from '../../lib/directory'
import { formatAge, formatAgeShort, formatPriceDelta, formatUsd } from '../../lib/format'
import { NationDirectory } from './NationDirectory'

const summary = loadSummary()
/** The fixed clock of the sample data; every age counts from it. */
const NOW = Date.parse(summary.generated_at)
const tripTypes = activeTripTypes(summary.calendar)
const requiredDays = summary.settings.min_baseline_days
const byIso = new Map(summary.nations.map((n) => [n.iso2, n]))
const cityName = new Map(summary.globe.points.map((p) => [p.city, p.city_name]))

interface HarnessProps {
  selectedIso?: string | null
  initial?: Partial<DirectoryQuery>
  openTypes?: typeof tripTypes
}

function Harness({ selectedIso = null, initial = {}, openTypes = tripTypes }: HarnessProps) {
  const [query, setQuery] = useState<DirectoryQuery>({ ...DEFAULT_QUERY, ...initial })
  return (
    <NationDirectory
      nations={summary.nations}
      points={summary.globe.points}
      arcs={summary.globe.arcs}
      tripTypes={openTypes}
      requiredDays={requiredDays}
      query={query}
      onQueryChange={setQuery}
      selectedIso={selectedIso}
    />
  )
}

const rows = () => screen.queryAllByTestId(/^nation-row-[A-Z]{2}$/)
const shownNations = () => rows().map((r) => byIso.get(r.dataset.iso2 ?? '')!)
const allShown = (n: NationSummary): TripRef | null => n.best_deal ?? n.cheapest
const select = (name: string) => screen.getByRole('combobox', { name })
/** The pill of a trip: the deal pill, or the warming pill. */
const pillText = (t: TripRef) =>
  t.status === 'VERIFIED' ? `${formatPriceDelta(t.scores.drop_pct!)} vs usual` : warmupText(t.sample_days, requiredDays)

/** Prices of the shown trips are ascending, and rows without one come last. */
function expectCheapestFirst(trips: Array<TripRef | null>) {
  const priced = trips.filter((t): t is TripRef => t !== null)
  expect(trips.slice(0, priced.length).every((t) => t !== null)).toBe(true)
  const prices = priced.map((t) => t.price_usd)
  expect(prices).toEqual([...prices].sort((a, b) => a - b))
}

function expectAlphabetical(nations: NationSummary[]) {
  const names = nations.map((n) => n.name)
  expect(names).toEqual([...names].sort((a, b) => a.localeCompare(b, 'en')))
}

// Only Date is faked, so timers and user-event run as usual.
beforeEach(() => {
  vi.useFakeTimers({ now: NOW, toFake: ['Date'] })
})
afterEach(() => {
  vi.useRealTimers()
})

describe('NationDirectory', () => {
  it('lists every nation of the summary once', () => {
    render(<Harness />)
    const total = summary.nations.length
    expect(rows()).toHaveLength(total)
    expect(new Set(rows().map((r) => r.dataset.iso2))).toEqual(new Set(masterIsoCodes()))
    expect(screen.getByText(`${total} of ${total}`)).toBeInTheDocument()
  })

  it("shows each nation's city and the trip it stands for with its age and its pill", () => {
    render(<Harness />)
    for (const n of summary.nations) {
      const row = screen.getByTestId(`nation-row-${n.iso2}`)
      const link = within(row).getByRole('link')
      expect(link).toHaveAttribute('href', `#nation/${n.iso2}`)
      expect(within(row).getByText(n.iso2)).toBeInTheDocument()
      const city = cityName.get(n.cities[0])!
      // Some cities share the name of their nation (Singapore, Singapore): the row then shows the name twice.
      expect(within(row).getAllByText(n.name)).toHaveLength(city === n.name ? 2 : 1)
      expect(within(row).getAllByText(city)).toHaveLength(city === n.name ? 2 : 1)
      const trip = allShown(n)
      const age = trip ? [formatAgeShort(trip.observed_at, NOW)] : []
      for (const text of trip ? [trip.label, ...age, formatUsd(trip.price_usd), pillText(trip)] : ['No price']) {
        expect(within(row).getByText(text)).toBeInTheDocument()
      }
      expect(within(row).queryAllByTitle(/^Checked /).map((el) => [el.title, el.textContent])).toEqual(
        trip ? [[`Checked ${formatAge(trip.observed_at, NOW)}`, ...age]] : [],
      )
      const label = trip ? `${n.name}, ${city}: ${trip.label}, ${formatUsd(trip.price_usd)}, ` : `${n.name}, ${city}: no price`
      expect(link.getAttribute('aria-label')?.startsWith(label)).toBe(true)
    }
  })

  it('reads a row as nation, city, trip, price, verdict and age', () => {
    render(<Harness />)
    const cheaper = summary.nations.find((n) => n.best_deal !== null && n.best_deal.scores.drop_pct! >= 1)!
    const deal = cheaper.best_deal!
    expect(deal.scores.color).not.toBe(deal.scores.provisional_color)
    expect(within(screen.getByTestId(`nation-row-${cheaper.iso2}`)).getByText(pillText(deal))).toHaveStyle({ color: deal.scores.color! })
    expect(within(screen.getByTestId(`nation-row-${cheaper.iso2}`)).getByRole('link')).toHaveAccessibleName(
      `${cheaper.name}, ${deal.city_name}: ${deal.label}, ${formatUsd(deal.price_usd)}, ${Math.round(deal.scores.drop_pct!)}% below usual, checked ${formatAge(deal.observed_at, NOW)}`,
    )
    const warming = summary.nations.find((n) => allShown(n)?.status === 'WARMING_UP')!
    const trip = allShown(warming)!
    const days = Math.min(trip.sample_days, requiredDays)
    expect(within(screen.getByTestId(`nation-row-${warming.iso2}`)).getByText(pillText(trip))).toHaveAttribute('title', warmupTitle(requiredDays))
    expect(within(screen.getByTestId(`nation-row-${warming.iso2}`)).getByRole('link')).toHaveAccessibleName(
      `${warming.name}, ${trip.city_name}: ${trip.label}, ${formatUsd(trip.price_usd)}, warming up ${days}/${requiredDays} days, checked ${formatAge(trip.observed_at, NOW)}`,
    )
  })

  it('counts the ages on while the page stays open', () => {
    vi.useFakeTimers({ now: NOW, toFake: ['Date', 'setInterval', 'clearInterval'] })
    render(<Harness />)
    const nation = summary.nations.find((n) => allShown(n)?.observed_at === summary.generated_at)!
    const row = within(screen.getByTestId(`nation-row-${nation.iso2}`))
    expect(row.getByTitle('Checked within the last hour')).toHaveTextContent('<1h ago')
    act(() => {
      vi.advanceTimersByTime(2 * 3_600_000)
    })
    expect(row.getByTitle('Checked 2 hours ago')).toHaveTextContent('2h ago')
    expect(row.getByRole('link', { name: /, checked 2 hours ago$/ })).toBeInTheDocument()
  })

  it('marks a gateway nation with its note', () => {
    render(<Harness />)
    const gateway = summary.nations.find((n) => n.is_gateway)!
    const mark = within(screen.getByTestId(`nation-row-${gateway.iso2}`)).getByText('gateway')
    expect(mark.closest('[title]')).toHaveAttribute('title', gateway.gateway_note)
  })

  it('searches nation names without accents, city names and city codes, and clears the filters', async () => {
    const user = userEvent.setup()
    render(<Harness />)
    const search = screen.getByRole('searchbox', { name: 'Search nation, city or code' })

    await user.type(search, 'cote')
    expect(rows().map((r) => r.dataset.iso2)).toEqual(['CI'])

    const point = summary.globe.points.find((p) => p.iso2 === 'JP')!
    for (const text of [point.city_name, point.city]) {
      await user.clear(search)
      await user.type(search, text)
      expect(rows().map((r) => r.dataset.iso2)).toContain('JP')
    }

    await user.clear(search)
    await user.type(search, 'no such nation zz')
    expect(rows()).toHaveLength(0)
    expect(screen.getByText('No nation matches these filters.')).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: 'Clear filters' }))
    expect(rows()).toHaveLength(summary.nations.length)
    expect(search).toHaveValue('')
  })

  it('filters by region and by status', async () => {
    const user = userEvent.setup()
    render(<Harness />)
    await user.selectOptions(select('Region'), 'Caribbean')
    const caribbean = summary.nations.filter((n) => n.region === 'Caribbean')
    expect(caribbean.length).toBeGreaterThan(0)
    expect(shownNations().map((n) => n.iso2).sort()).toEqual(caribbean.map((n) => n.iso2).sort())

    await user.selectOptions(select('Region'), 'All regions')
    await user.selectOptions(select('Status'), 'No price')
    expect(rows()).toHaveLength(summary.stats.nations_no_data)
    expect(shownNations().every((n) => n.coverage === 'NO_DATA')).toBe(true)
  })

  it('offers the trip types with an active slot and lists the nations within reach of one', async () => {
    const user = userEvent.setup()
    render(<Harness />)
    expect(within(select('Trip type')).getAllByRole('option').map((o) => o.textContent)).toEqual([
      'All trip types',
      ...tripTypes.map((t) => t.label),
    ])

    await user.selectOptions(select('Trip type'), tripTypes.find((t) => t.trip === 'long_weekend')!.label)
    const inReach = new Set(summary.globe.points.filter((p) => p.eligible.includes('long_weekend')).map((p) => p.iso2))
    expect(inReach.size).toBeGreaterThan(0)
    expect(new Set(rows().map((r) => r.dataset.iso2))).toEqual(inReach)
    for (const n of shownNations()) {
      const row = screen.getByTestId(`nation-row-${n.iso2}`)
      const trip = n.by_trip.long_weekend
      expect(within(row).getByText(trip ? formatUsd(trip.price_usd) : 'No price')).toBeInTheDocument()
    }
  })

  it('counts a trip type whose last slot has closed as all trip types', () => {
    const openTypes = tripTypes.filter((t) => t.trip !== 'long_weekend')
    render(<Harness initial={{ trip: 'long_weekend' }} openTypes={openTypes} />)
    expect(select('Trip type')).toHaveDisplayValue('All trip types')
    expect(rows()).toHaveLength(summary.nations.length)
    const priced = summary.nations.find((n) => n.by_trip.long_weekend === null && allShown(n) !== null)!
    expect(within(screen.getByTestId(`nation-row-${priced.iso2}`)).getByText(formatUsd(allShown(priced)!.price_usd))).toBeInTheDocument()
  })

  it('lists a deal of the chosen trip type also when a cheaper trip of that type is none', async () => {
    const user = userEvent.setup()
    render(<Harness initial={{ trip: 'break_11', status: 'deals' }} />)
    const deals = summary.globe.arcs.filter((a) => a.trip === 'break_11' && isDeal(a))
    expect(new Set(rows().map((r) => r.dataset.iso2))).toEqual(new Set(deals.map((a) => a.iso2)))
    const nation = shownNations().find((n) => !isDeal(n.by_trip.break_11))!
    const best = deals.filter((a) => a.iso2 === nation.iso2).reduce((a, b) => (b.scores.deal_score! > a.scores.deal_score! ? b : a))
    const row = () => within(screen.getByTestId(`nation-row-${nation.iso2}`))
    expect(row().getByText(formatUsd(best.price_usd))).toBeInTheDocument()
    expect(row().getByText(pillText(best))).toBeInTheDocument()

    // By price the list keeps the deals; without the filter it shows the cheapest trips.
    await user.selectOptions(select('Sort'), 'Cheapest price')
    expect(row().getByText(formatUsd(best.price_usd))).toBeInTheDocument()
    await user.selectOptions(select('Status'), 'All statuses')
    expect(row().getByText(formatUsd(nation.by_trip.break_11!.price_usd))).toBeInTheDocument()
  })

  it('sorts alphabetically and by the cheapest price, with and without a trip type', async () => {
    const user = userEvent.setup()
    render(<Harness />)
    await user.selectOptions(select('Sort'), 'Alphabetical')
    expect(rows()).toHaveLength(summary.nations.length)
    expectAlphabetical(shownNations())

    await user.selectOptions(select('Sort'), 'Cheapest price')
    expectCheapestFirst(shownNations().map((n) => n.cheapest))
    const dearDeal = summary.nations.find((n) => n.best_deal !== null && n.cheapest!.price_usd < n.best_deal.price_usd)!
    const row = within(screen.getByTestId(`nation-row-${dearDeal.iso2}`))
    expect(row.getByText(formatUsd(dearDeal.cheapest!.price_usd))).toBeInTheDocument()

    await user.selectOptions(select('Trip type'), tripTypes.find((t) => t.trip === 'break_8')!.label)
    expectCheapestFirst(shownNations().map((n) => n.by_trip.break_8))
    await user.selectOptions(select('Sort'), 'Alphabetical')
    expectAlphabetical(shownNations())
  })

  it('marks the selected nation and moves the focus with the arrow keys, Home and End', async () => {
    const user = userEvent.setup()
    const selectedIso = summary.nations[4].iso2
    render(<Harness selectedIso={selectedIso} />)
    const selected = within(screen.getByTestId(`nation-row-${selectedIso}`)).getByRole('link')
    expect(selected).toHaveAttribute('aria-current', 'true')
    expect(selected).toHaveAttribute('tabindex', '0')
    expect(screen.getAllByRole('link').filter((l) => l.getAttribute('tabindex') === '0')).toHaveLength(1)

    selected.focus()
    const index = rows().findIndex((r) => r.dataset.iso2 === selectedIso)
    await user.keyboard('{ArrowDown}')
    expect(document.activeElement).toBe(within(rows()[index + 1]).getByRole('link'))
    await user.keyboard('{ArrowUp}')
    expect(document.activeElement).toBe(selected)
    await user.keyboard('{End}')
    expect(document.activeElement).toBe(within(rows()[rows().length - 1]).getByRole('link'))
    await user.keyboard('{Home}')
    expect(document.activeElement).toBe(within(rows()[0]).getByRole('link'))
  })
})
