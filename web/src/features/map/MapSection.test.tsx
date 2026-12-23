import { act, fireEvent, render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { GlobeArc, SummaryBundle } from '../../types/bundles'
import { loadSummary } from '../../test/fixtures'
import { TIER_LABELS, WARMING_COLOR } from '../../lib/colors'
import { formatAge, formatDates, formatTrip, formatUsd } from '../../lib/format'
import type { TripFilter } from '../../lib/globeData'
import { MapSection } from './MapSection'
import { projector } from './geometry'

const summary = loadSummary()
/** The fixed clock of the sample data; every age counts from it. */
const NOW = Date.parse(summary.generated_at)
const HOUR = 3_600_000
/** The size of the map where nothing measures it, as in jsdom. */
const SIZE = 676
const project = projector(summary.home, SIZE)
const points = new Map(summary.globe.points.map((p) => [p.city, p]))
const best = summary.globe.arcs.filter((a) => a.is_city_best)

interface Options {
  bundle?: SummaryBundle
  trip?: TripFilter
  nation?: string | null
  city?: string | null
}

function renderSection({ bundle = summary, trip = 'all', nation = null, city = null }: Options = {}) {
  const onSelectCity = vi.fn<(iso2: string, city: string) => void>()
  const ui = (t: TripFilter) => <MapSection summary={bundle} trip={t} selectedNation={nation} selectedCity={city} onSelectCity={onSelectCity} />
  const view = render(ui(trip))
  return { ...view, onSelectCity, show: (t: TripFilter) => view.rerender(ui(t)) }
}

const stored = (key: string): unknown => JSON.parse(window.localStorage.getItem(key) ?? 'null')
const withArcs = (keep: (a: GlobeArc) => boolean): SummaryBundle => ({
  ...summary,
  globe: { ...summary.globe, arcs: summary.globe.arcs.filter(keep) },
})
const setSlider = (value: number) => fireEvent.change(screen.getByRole('slider'), { target: { value: String(value) } })
const deals = () => within(screen.getByRole('region', { name: 'Best deals' }))
const drawing = () => screen.getByTestId('range-map')
const route = (city: string) => drawing().querySelector(`[data-route="${city}"]`)
const dot = (city: string) => drawing().querySelector(`[data-city="${city}"]`)!
/** The labels on the map: city, and price where it has one. */
const labels = () => [...screen.getByTestId('map-labels').querySelectorAll('[data-label]')].map((el) => el.textContent)
const caption = () => screen.getByText(/ drawn, /)

/** Moves the mouse to a place on the map, or clicks there. */
function pointAt(place: { lat: number; lon: number }, event: 'pointerMove' | 'click' = 'pointerMove', init: object = {}) {
  const [clientX, clientY] = project(place)
  fireEvent[event](drawing(), { clientX, clientY, pointerType: 'mouse', ...init })
}

// Only Date is faked, so timers and user-event run as usual.
beforeEach(() => {
  vi.useFakeTimers({ now: NOW, toFake: ['Date'] })
})
afterEach(() => {
  vi.useRealTimers()
})

/** The deals the list must show: the five VERIFIED arcs with the highest deal score, then lower price, then order. */
function expectedDeals(arcs: readonly GlobeArc[]): GlobeArc[] {
  return arcs
    .filter((a) => a.status === 'VERIFIED')
    .map((a, i) => ({ a, i }))
    .sort(
      (x, y) =>
        y.a.scores.deal_score! - x.a.scores.deal_score! ||
        y.a.scores.drop_pct! - x.a.scores.drop_pct! ||
        x.a.price_usd - y.a.price_usd ||
        x.i - y.i,
    )
    .slice(0, 5)
    .map((x) => x.a)
}

describe('the range map', () => {
  it('draws the route of the best trip of each city and one dot per city, without WebGL', () => {
    renderSection()
    expect(screen.getByRole('img', { name: `Range map: ${best.length} trips with a price, drawn from home to their cities` })).toBeInTheDocument()
    expect([...drawing().querySelectorAll('[data-route]')].map((el) => el.getAttribute('data-route')).sort()).toEqual(best.map((a) => a.city).sort())
    expect(drawing().querySelectorAll('[data-city]')).toHaveLength(summary.globe.points.length)
    expect(screen.getByText('6 h')).toBeInTheDocument()
    expect(screen.getByText('10 h')).toBeInTheDocument()
    expect(screen.getByText('24 h')).toBeInTheDocument()
  })

  it('colors a route by its deal color, or cyan while the trip warms up', () => {
    renderSection()
    const verified = best.find((a) => a.status === 'VERIFIED')!
    expect(route(verified.city)).toHaveAttribute('stroke', verified.scores.color)
    expect(route(best.find((a) => a.status === 'WARMING_UP')!.city)).toHaveAttribute('stroke', WARMING_COLOR)
  })

  it('draws the trips of the chosen type only, and the cities beyond its reach as small rings', () => {
    renderSection({ trip: 'long_weekend' })
    const cities = new Set(summary.globe.arcs.filter((a) => a.trip === 'long_weekend').map((a) => a.city))
    expect([...drawing().querySelectorAll('[data-route]')].map((el) => el.getAttribute('data-route')).sort()).toEqual([...cities].sort())
    const far = summary.globe.points.find((p) => !p.eligible.includes('long_weekend'))!
    const near = summary.globe.points.find((p) => cities.has(p.city))!
    expect(dot(far.city)).toHaveAttribute('fill', 'none')
    expect(Number(dot(far.city).getAttribute('r'))).toBeLessThan(Number(dot(near.city).getAttribute('r')))
  })

  it('names the five best deals with their prices, as far as there is room', () => {
    renderSection()
    const names = expectedDeals(best).map((a) => `${a.city_name} ${formatUsd(a.price_usd)}`)
    expect(labels().length).toBeGreaterThanOrEqual(3)
    for (const label of labels()) expect(names).toContain(label)
  })

  it('marks an open nation: its shape, its route above the others and its name', () => {
    const arc = best.find((a) => a.iso2 === 'JP')!
    renderSection({ nation: 'JP' })
    expect(drawing().querySelector('[data-nation="JP"]')).toBeInTheDocument()
    expect(labels()).toEqual([`${arc.city_name} ${formatUsd(arc.price_usd)}`])
    const width = (city: string) => Number(route(city)!.getAttribute('stroke-width'))
    const other = best.find((a) => a.iso2 !== 'JP')!
    expect(width(arc.city)).toBeGreaterThan(width(other.city))
    expect(Number(route(other.city)!.getAttribute('stroke-opacity'))).toBeLessThan(0.3)
    // The best deals make room for the nation.
    expect(screen.queryByRole('region', { name: 'Best deals' })).toBeNull()
  })

  it('opens the nation of the city or route under a click, and nothing on open water', () => {
    const { onSelectCity } = renderSection()
    const arc = best[0]
    const p = points.get(arc.city)!
    pointAt(p, 'click')
    expect(onSelectCity).toHaveBeenLastCalledWith(p.iso2, p.city)
    fireEvent.click(drawing(), { clientX: 3, clientY: 3 })
    pointAt(summary.home, 'click')
    expect(onSelectCity).toHaveBeenCalledOnce()
  })
})

describe('the tooltip of the map', () => {
  const tip = () => screen.queryByRole('tooltip')

  it('describes the trip of the city under the pointer, and goes with the pointer', () => {
    renderSection()
    const arc = best.find((a) => a.status === 'VERIFIED' && a.stops === 1)!
    expect(tip()).toBeNull()
    pointAt(points.get(arc.city)!)
    // Two cities can lie so close that the neighbor is nearer; the sample has room around this one.
    expect(tip()).toHaveTextContent(`${arc.city_name}, ${arc.nation}`)
    for (const text of [
      `${arc.label}, ${formatUsd(arc.price_usd)}`,
      formatTrip(arc.depart_date, arc.return_date, arc.days),
      TIER_LABELS[arc.scores.tier!],
      `Checked ${formatAge(arc.observed_at, NOW)}, from ${arc.origin}, up to 1 stop`,
    ]) {
      expect(tip()).toHaveTextContent(text)
    }
    fireEvent.pointerLeave(drawing())
    expect(tip()).toBeNull()
  })

  it('counts the days of a trip that is warming up', () => {
    renderSection()
    const arc = best.find((a) => a.status === 'WARMING_UP')!
    pointAt(points.get(arc.city)!)
    const required = summary.settings.min_baseline_days
    expect(tip()).toHaveTextContent(`Warming up, ${Math.min(arc.sample_days, required)} of ${required} days`)
  })

  it('says why a city has no route', () => {
    const { show } = renderSection()
    pointAt(summary.globe.points.find((p) => p.best === null)!)
    expect(tip()).toHaveTextContent(/No price$/)
    show('long_weekend')
    const far = summary.globe.points.find((p) => p.iso2 === 'JP')!
    pointAt(far)
    expect(tip()).toHaveTextContent(`${far.city_name}, Japan`)
    expect(tip()).toHaveTextContent('Not looked for. Too far for: Long weekend')
  })

  it('names the home airports at home', () => {
    renderSection()
    pointAt(summary.home)
    expect(tip()).toHaveTextContent(
      `HomeThe middle of your six home airports (${summary.origins.map((o) => o.iata).join(', ')}). Every price is the cheapest of the six.`,
    )
  })

  it('stays away on a touch screen, where a tap opens the nation', () => {
    renderSection()
    pointAt(summary.home, 'pointerMove', { pointerType: 'touch' })
    expect(tip()).toBeNull()
  })
})

describe('best deals', () => {
  it('lists the five best trips on the map with price, dates, home airport and verdict', () => {
    renderSection()
    const expected = expectedDeals(best)
    expect(expected).toHaveLength(5)
    const links = deals().getAllByRole('link')
    expect(links.map((l) => l.getAttribute('href'))).toEqual(expected.map((a) => `#nation/${a.iso2}/${a.city}`))
    links.forEach((link, i) => {
      const a = expected[i]
      for (const text of [a.city_name, formatUsd(a.price_usd), `${formatDates(a.depart_date, a.return_date)}, ${a.origin}`]) expect(link).toHaveTextContent(text)
      expect(within(link).getByText(/% below usual$/)).toBeInTheDocument()
      // The nation, the type of the trip and the age of the price stand in the title.
      expect(link).toHaveAttribute('title', `${a.city_name}, ${a.nation}: ${a.label}, checked ${formatAge(a.observed_at, NOW)}`)
    })
  })

  it('orders deals of one score by the larger drop, then by the lower price', () => {
    const arcs = best
      .filter((a) => a.status === 'VERIFIED')
      .slice(0, 6)
      .map((a, i): GlobeArc => ({ ...a, price_usd: i < 2 ? 900 - i : 900 + i, scores: { ...a.scores, deal_score: 100, drop_pct: i < 2 ? 40 : 40 + i } }))
    renderSection({ bundle: { ...summary, globe: { ...summary.globe, arcs } } })
    expect(deals().getAllByRole('link').map((l) => l.getAttribute('href'))).toEqual([5, 4, 3, 2, 1].map((i) => `#nation/${arcs[i].iso2}/${arcs[i].city}`))
  })

  it('counts the ages on while the page stays open', () => {
    vi.useFakeTimers({ now: NOW, toFake: ['Date', 'setInterval', 'clearInterval'] })
    const deal = best.find((a) => a.status === 'VERIFIED' && a.observed_at === summary.generated_at)!
    renderSection({ bundle: withArcs((a) => a.key === deal.key) })
    expect(deals().getByRole('link').title).toMatch(/checked within the last hour$/)
    act(() => {
      vi.advanceTimersByTime(2 * HOUR)
    })
    expect(deals().getByRole('link').title).toMatch(/checked 2 hours ago$/)
  })

  it('says how a trip gets a deal score when no trip has one', () => {
    renderSection({ bundle: withArcs((a) => a.status !== 'VERIFIED') })
    const text = `No deal scores yet. A trip gets one once SkyWatch has its price from ${summary.settings.min_baseline_days} earlier days.`
    expect(deals().getByText(text)).toBeInTheDocument()
    // The slider is not the reason, so its button would not help.
    setSlider(40)
    expect(deals().getByText(text)).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Show all prices' })).toBeNull()
  })

  it('says that only the chosen trip type has no deal score yet', () => {
    const { show } = renderSection({ bundle: withArcs((a) => a.trip !== 'long_weekend' || a.status !== 'VERIFIED') })
    expect(deals().getAllByRole('link').length).toBeGreaterThan(0)
    show('long_weekend')
    expect(
      deals().getByText(
        `No trip of the type "Long weekend" has a deal score yet. A trip gets one once SkyWatch has its price from ${summary.settings.min_baseline_days} earlier days.`,
      ),
    ).toBeInTheDocument()
    expect(deals().queryAllByRole('link')).toHaveLength(0)
  })

  it('says when the slider hides every deal, and shows all prices again with one click', async () => {
    const user = userEvent.setup()
    const { show } = renderSection({ bundle: withArcs((a) => (a.scores.drop_pct ?? 0) < 40) })
    const before = deals().getAllByRole('link').map((l) => l.getAttribute('href'))
    setSlider(40)
    expect(deals().getByText('No trip is at least 40% below its usual price.')).toBeInTheDocument()
    expect(deals().queryAllByRole('link')).toHaveLength(0)
    show('long_weekend')
    expect(deals().getByText('No trip of the type "Long weekend" is at least 40% below its usual price.')).toBeInTheDocument()
    show('all')
    await user.click(deals().getByRole('button', { name: 'Show all prices' }))
    expect(screen.getByRole('slider')).toHaveAttribute('aria-valuetext', 'All prices')
    expect(deals().getAllByRole('link').map((l) => l.getAttribute('href'))).toEqual(before)
  })
})

describe('the controls of the map', () => {
  it('counts the drawn trips and says what they are', () => {
    const { show } = renderSection()
    expect(caption()).toHaveTextContent(`${best.length} trips drawn, the best trip per city. Select a route or a city to open its nation.`)
    show('long_weekend')
    const cities = new Set(summary.globe.arcs.filter((a) => a.trip === 'long_weekend').map((a) => a.city))
    expect(caption()).toHaveTextContent(`${cities.size} trips drawn, long weekend. Select`)
  })

  it('switches the color mode, stores it and describes the colors of both modes', async () => {
    const user = userEvent.setup()
    renderSection()
    const clamp = summary.settings.clamp_pct
    const key = screen.getByRole('region', { name: 'Color shows' })
    expect(within(key).getByRole('radio', { name: 'Deal score' })).toBeChecked()

    // Cheap is on the left: the ends, the bar and the marks of the tiers (30, 15, 5, -5 and -20% below usual).
    expect(key).toHaveTextContent(new RegExp(`${clamp}% below usual\\s*Usual\\s*${clamp}% above`))
    expect(key.innerHTML).toMatch(/linear-gradient\(to right, (#00E676|rgb\(0, 230, 118\)) 0/i)
    const marks = [...key.querySelectorAll<HTMLElement>('[style*="left"]')].map((mark) => mark.style.left)
    expect(marks).toEqual(['12.5%', '31.25%', '43.75%', '56.25%', '75%'])
    for (const text of ['Warming up', 'No price', 'Too far']) expect(within(key).getByText(text)).toBeInTheDocument()

    const warming = best.find((a) => a.status === 'WARMING_UP')!
    const preview = within(key).getByRole('radio', { name: 'Preview score' })
    expect(preview.closest('label')).toHaveAttribute(
      'title',
      'Colors every trip with a price by its preview score, which compares its price per kilometre with similar trips.',
    )
    await user.click(preview)
    expect(stored('skywatch.globe.colorMode')).toBe('preview')
    expect(key).toHaveTextContent(/Score 100\s*Score 50\s*Score 0/)
    expect(within(key).queryByText('Warming up')).toBeNull()
    expect(route(warming.city)).toHaveAttribute('stroke', warming.scores.provisional_color)
    pointAt(points.get(warming.city)!)
    expect(screen.getByRole('tooltip')).toHaveTextContent(`Preview score ${Math.round(warming.scores.provisional_value_score!)}`)
  })

  it('keeps only deals at least as far below usual as the slider says', () => {
    // The slider is not stored: it starts at all prices whatever the browser holds, and writes nothing.
    window.localStorage.setItem('skywatch.globe.minDrop', '35')
    renderSection()
    const slider = screen.getByRole('slider', { name: 'Deal filter' })
    expect(slider).toHaveAttribute('aria-valuetext', 'All prices')
    expect(slider).toHaveAttribute('step', '5')
    setSlider(20)
    expect(slider).toHaveAttribute('aria-valuetext', 'Deals at least 20% below usual')
    expect(stored('skywatch.globe.minDrop')).toBe(35)
    const kept = best.filter((a) => a.status === 'VERIFIED' && a.scores.drop_pct! >= 20)
    expect(caption()).toHaveTextContent(`${kept.length} trips drawn, the best trip per city`)
    expect(drawing().querySelectorAll('[data-route]')).toHaveLength(kept.length)
  })

  it('says that the globe needs WebGL where the browser has none, and leads back to the range map', async () => {
    const user = userEvent.setup()
    renderSection()
    expect(screen.queryByRole('switch', { name: 'Auto-rotate' })).toBeNull()
    await user.click(screen.getByRole('radio', { name: 'Globe' }))
    const message = screen.getByTestId('deal-globe-fallback')
    expect(message).toHaveTextContent('The globe needs WebGL')
    expect(message).toHaveTextContent('This browser has WebGL turned off or unsupported. The range map shows the same trips.')
    await user.click(within(message).getByRole('button', { name: 'Show the range map' }))
    expect(drawing()).toBeInTheDocument()
    expect(screen.getByRole('radio', { name: 'Range map' })).toBeChecked()
  })
})
