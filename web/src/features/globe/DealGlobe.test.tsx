import { act, render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { GlobeArc, GlobePoint } from '../../types/bundles'
import { globeCanvas, lastGlobePropsRef, lastViewRef } from '../../test/globeMock'
import { loadSummary } from '../../test/fixtures'
import type { TripFilter } from '../../lib/globeData'
import { formatUsd } from '../../lib/format'
import { MapSection } from '../map/MapSection'
import { GLOBE_COLORS } from './texture'

// jsdom has no WebGL; the globe itself is the recording mock of src/test/globeMock.tsx.
vi.mock('../../lib/webgl', () => ({ hasWebGL: () => true }))

const summary = loadSummary()
const { points, arcs } = summary.globe
const cityIndex = new Map(points.map((p) => [p.city, p]))
const best = arcs.filter((a) => a.is_city_best)

type Accessor<T> = (d: object) => T
const props = () => lastGlobePropsRef.current!
const accessor = <T,>(name: string) => props()[name] as Accessor<T>
const drawnArcs = () => props().arcsData as GlobeArc[]
/** Home first, then the cities. */
const drawnPoints = () => props().pointsData as object[]
const pointOf = (city: string) => drawnPoints()[1 + points.findIndex((p) => p.city === city)]

interface Options {
  trip?: TripFilter
  nation?: string | null
  city?: string | null
}

async function renderGlobe({ trip = 'all', nation = null, city = null }: Options = {}) {
  window.localStorage.setItem('skywatch.map.view', JSON.stringify('globe'))
  const onSelectCity = vi.fn<(iso2: string, city: string) => void>()
  render(
    <MapSection
      summary={summary}
      trip={trip}
      selectedNation={city ? (cityIndex.get(city)?.iso2 ?? null) : nation}
      selectedCity={city}
      onSelectCity={onSelectCity}
    />,
  )
  return { globe: await screen.findByTestId('globe-mock'), onSelectCity }
}

/** The pointer goes over something on the globe, or away from it (null). */
const hover = (kind: 'Arc' | 'Point', d: object | null) => act(() => accessor<void>(`on${kind}Hover`)(d as object))

function stubReducedMotion() {
  vi.stubGlobal('matchMedia', (query: string) => ({
    media: query,
    matches: query === '(prefers-reduced-motion: reduce)',
    addEventListener: () => {},
    removeEventListener: () => {},
  }))
}

afterEach(() => {
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

describe('the globe', () => {
  it('comes with a click in the place of the range map, and the browser keeps the choice', async () => {
    render(<MapSection summary={summary} trip="all" selectedNation={null} selectedCity={null} onSelectCity={() => {}} />)
    expect(screen.queryByTestId('globe-mock')).toBeNull()
    await userEvent.click(screen.getByRole('radio', { name: 'Globe' }))
    expect(await screen.findByTestId('globe-mock')).toBeInTheDocument()
    expect(screen.queryByTestId('range-map')).toBeNull()
    expect(screen.getByRole('img', { name: `Globe: ${best.length} trips with a price, drawn from home to their cities` })).toBeInTheDocument()
    expect(window.localStorage.getItem('skywatch.map.view')).toBe('"globe"')
  })

  it('draws one home point at summary.home with one ring, and one point per city', async () => {
    const { globe } = await renderGlobe()
    expect(globe).toHaveAttribute('data-points', String(1 + points.length))
    expect(globe).toHaveAttribute('data-rings', '1')
    expect([props().pointLat, props().pointLng]).toEqual(['lat', 'lon'])
    expect(drawnPoints()).toEqual([summary.home, ...points])
  })

  it('draws the best trip of each city, from home to the city', async () => {
    const { globe } = await renderGlobe()
    expect(drawnArcs().map((a) => a.key)).toEqual(best.map((a) => a.key))
    expect(globe).toHaveAttribute('data-arcs', String(best.length))
    const at = (name: string, d: object) => {
      const value = props()[name]
      return typeof value === 'function' ? (value as Accessor<number>)(d) : value
    }
    for (const a of drawnArcs()) {
      const p = cityIndex.get(a.city)!
      expect(['arcStartLat', 'arcStartLng', 'arcEndLat', 'arcEndLng'].map((name) => at(name, a))).toEqual([summary.home.lat, summary.home.lon, p.lat, p.lon])
    }
  })

  it('draws only trips of the chosen type, at most one per city', async () => {
    await renderGlobe({ trip: 'break_8' })
    const withType = new Set(arcs.filter((a) => a.trip === 'break_8').map((a) => a.city))
    expect(drawnArcs().length).toBe(withType.size)
    expect(drawnArcs().every((a) => a.trip === 'break_8')).toBe(true)
    expect(new Set(drawnArcs().map((a) => a.city)).size).toBe(withType.size)
  })

  it('opens the nation of a clicked city or route, and nothing at home', async () => {
    const { onSelectCity } = await renderGlobe()
    const p: GlobePoint = points[0]
    act(() => accessor<void>('onPointClick')(pointOf(p.city)))
    expect(onSelectCity).toHaveBeenLastCalledWith(p.iso2, p.city)
    const a = drawnArcs()[0]
    act(() => accessor<void>('onArcClick')(a))
    expect(onSelectCity).toHaveBeenLastCalledWith(a.iso2, a.city)
    act(() => accessor<void>('onPointClick')(drawnPoints()[0]))
    expect(onSelectCity).toHaveBeenCalledTimes(2)
  })

  it('makes the route under the pointer thick and lets it run, and shows the tooltip of the range map', async () => {
    await renderGlobe()
    const target = best.find((a) => a.status === 'VERIFIED')!
    hover('Arc', target)
    const [color, stroke, dash] = [accessor<string[]>('arcColor'), accessor<number | null>('arcStroke'), accessor<number>('arcDashAnimateTime')]
    for (const a of drawnArcs()) {
      for (const c of color(a)) expect(c).toMatch(/^rgba\(\d+,\d+,\d+,[\d.]+\)$/)
      expect(stroke(a) === 0.5).toBe(a.city === target.city)
      expect(dash(a)).toBe(a.city === target.city ? 2400 : 0)
    }
    expect(screen.getByRole('tooltip')).toHaveTextContent(`${target.city_name}, ${target.nation}`)
    hover('Point', drawnPoints()[0])
    expect(screen.getByRole('tooltip')).toHaveTextContent('The middle of your six home airports')
  })

  /** The names on the globe, as text. */
  const names = () => (props().htmlElementsData as object[]).map((d) => accessor<HTMLElement>('htmlElement')(d).textContent)

  it('names the best deals like the range map, with thicker routes and larger dots', async () => {
    await renderGlobe()
    const links = within(screen.getByRole('region', { name: 'Best deals' })).getAllByRole('link')
    const deals = links.map((link) => best.find((a) => link.getAttribute('href') === `#nation/${a.iso2}/${a.city}`)!)
    expect(names().length).toBeGreaterThan(0)
    const texts = deals.map((a) => `${a.city_name} ${formatUsd(a.price_usd)}`)
    expect(names().filter((n) => !texts.includes(n ?? ''))).toEqual([])
    const top = new Set(deals.map((a) => a.city))
    const [stroke, radius] = [accessor<number | null>('arcStroke'), accessor<number>('pointRadius')]
    expect(new Set(drawnArcs().filter((a) => stroke(a) !== null).map((a) => a.city))).toEqual(top)
    const colors = accessor<string[]>('arcColor')
    expect(drawnArcs().filter((a) => colors(a)[1].endsWith(',1)')).map((a) => a.city).sort()).toEqual([...top].sort())
    const others = best.filter((a) => !top.has(a.city)).map((a) => radius(pointOf(a.city)))
    expect(Math.min(...deals.map((a) => radius(pointOf(a.city))))).toBeGreaterThan(Math.max(...others))
  })

  it('names only the selected city while one is open', async () => {
    const { city, city_name } = best[0]
    await renderGlobe({ city })
    expect(names()).toEqual([`${city_name} ${formatUsd(best[0].price_usd)}`])
  })

  it('writes a name on the side of its dot that faces the middle, so that the edge does not cut it off', async () => {
    await renderGlobe()
    const place = (props().htmlElementsData as Array<{ lon: number }>)[0]
    const name = accessor<HTMLElement>('htmlElement')(place).firstElementChild
    const turnTo = accessor<void>('onZoom')
    turnTo({ lat: 0, lng: place.lon - 60, altitude: 1.5 })
    expect(name).toHaveAttribute('data-side', 'left')
    turnTo({ lat: 0, lng: place.lon + 60, altitude: 1.5 })
    expect(name).toHaveAttribute('data-side', 'right')
  })

  it('waits a moment before the tooltip goes, so that it does not flicker between a route and its city', async () => {
    await renderGlobe()
    vi.useFakeTimers()
    hover('Arc', best[0])
    hover('Arc', null)
    expect(screen.getByRole('tooltip')).toBeInTheDocument()
    act(() => void vi.advanceTimersByTime(200))
    expect(screen.queryByRole('tooltip')).toBeNull()
    vi.useRealTimers()
  })

  it('highlights the trips of an open nation, draws its border and flies there', async () => {
    await renderGlobe({ nation: 'JP' })
    const stroke = accessor<number | null>('arcStroke')
    expect(drawnArcs().some((a) => a.iso2 === 'JP')).toBe(true)
    for (const a of drawnArcs()) expect(stroke(a)).toBe(a.iso2 === 'JP' ? 0.5 : null)
    const pink = GLOBE_COLORS.route
    const [route, dot] = [accessor<string[]>('arcColor'), accessor<string>('pointColor')]
    expect(drawnArcs().filter((a) => route(a).includes(pink)).map((a) => a.iso2)).toEqual(['JP'])
    expect(points.filter((p) => dot(pointOf(p.city)) === pink).map((p) => p.iso2)).toEqual(['JP'])
    expect(props().polygonsData).toMatchObject([{ properties: { name: 'Japan' } }])
    const { lat, lon } = summary.nations.find((n) => n.iso2 === 'JP')!.centroid
    expect(lastViewRef.current).toMatchObject({ lat, lng: lon })
  })

  it('adds a ping at the selected city and flies there', async () => {
    const { city, lat, lon } = points[0]
    const { globe } = await renderGlobe({ city })
    expect(globe).toHaveAttribute('data-rings', '2')
    expect(lastViewRef.current).toMatchObject({ lat, lng: lon })
  })

  it('outlines the cities a trip type does not reach and keeps them small', async () => {
    await renderGlobe({ trip: 'long_weekend' })
    const tooFar = points.filter((p) => !p.eligible.includes('long_weekend'))
    expect(tooFar.length).toBeGreaterThan(0)
    expect((props().pathsData as Array<{ city: string }>).map((h) => h.city)).toEqual(tooFar.map((p) => p.city))
    const radius = accessor<number>('pointRadius')
    const near = arcs.find((a) => a.trip === 'long_weekend')!
    expect(radius(pointOf(tooFar[0].city))).toBeLessThan(radius(pointOf(near.city)))
  })

  it('turns by itself unless the switch is off', async () => {
    await renderGlobe()
    const toggle = screen.getByRole('switch', { name: 'Auto-rotate', checked: true })
    await userEvent.click(toggle)
    expect(toggle).toHaveAttribute('aria-checked', 'false')
    expect(window.localStorage.getItem('skywatch.globe.autoRotate')).toBe('false')
  })

  it('has no switch for turning while a nation is open, because the globe stands still then', async () => {
    await renderGlobe({ nation: 'JP' })
    expect(screen.queryByRole('switch', { name: 'Auto-rotate' })).toBeNull()
  })

  it('stands still and draws no ring under reduced motion, and says so', async () => {
    stubReducedMotion()
    const { globe } = await renderGlobe()
    expect(globe).toHaveAttribute('data-rings', '0')
    expect(screen.getByRole('switch', { name: 'Auto-rotate', checked: false })).toBeDisabled()
    expect(screen.getByText('Auto-rotate is off while reduced motion is requested.')).toBeInTheDocument()
    expect(props().pathsData).toEqual([])
  })
})

describe('a globe that stops', () => {
  beforeEach(() => void vi.spyOn(console, 'error').mockImplementation(() => {}))

  it('gives way to a message that loads the page again or shows the range map', async () => {
    await renderGlobe()
    expect(screen.queryByTestId('deal-globe-fallback')).not.toBeInTheDocument()
    act(() => void globeCanvas.dispatchEvent(new Event('webglcontextlost')))
    const message = screen.getByTestId('deal-globe-fallback')
    expect(screen.queryByTestId('globe-mock')).not.toBeInTheDocument()
    expect(message).toHaveTextContent('The globe stopped')
    expect(message).toHaveTextContent('It failed to load or lost its WebGL context. The range map, the list and the nation pages keep working.')
    // The best deals stay beside it.
    expect(screen.getByRole('heading', { name: 'Best deals' })).toBeInTheDocument()
    const reload = vi.fn<() => void>()
    vi.stubGlobal('location', { reload })
    await userEvent.click(within(message).getByRole('button', { name: 'Try the globe again' }))
    expect(reload).toHaveBeenCalledOnce()
    await userEvent.click(within(message).getByRole('button', { name: 'Show the range map' }))
    expect(screen.getByTestId('range-map')).toBeInTheDocument()
  })
})
