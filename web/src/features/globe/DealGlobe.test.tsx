import { act, render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { GlobeArc } from '../../types/bundles'
import { globeCanvas, lastGlobePropsRef, lastViewRef } from '../../test/globeMock'
import { loadSummary } from '../../test/fixtures'
import { type PointView, type TripFilter, arcsByCity, pointView, selectArcs } from '../../lib/globeData'
import { reloadPage } from '../../lib/page'
import DealGlobe, { type ArcDatum, type CityDatum, type HomeDatum, type PointDatum } from './DealGlobe'
import { GlobeSection } from './GlobeSection'

// jsdom has no WebGL; the globe itself is the recording mock of src/test/globeMock.tsx.
vi.mock('../../lib/webgl', () => ({ hasWebGL: () => true }))
vi.mock('../../lib/page', () => ({ reloadPage: vi.fn<() => void>() }))

const summary = loadSummary()
const cityIndex = new Map(summary.globe.points.map((p) => [p.city, p]))

type Accessor<T> = (d: object) => T
const globeProps = () => lastGlobePropsRef.current!
const passedArcs = () => globeProps().arcsData as ArcDatum[]
const passedPoints = () => globeProps().pointsData as PointDatum[]

describe('GlobeSection feeds the globe', () => {
  beforeEach(() => {
    // useElementSize measures the frame; the globe renders only at a non-zero size.
    vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockReturnValue({ width: 800, height: 600 } as DOMRect)
  })
  afterEach(() => {
    vi.restoreAllMocks()
  })

  async function renderSection(selectedCity: string | null = null, selectedNation: string | null = null) {
    const onSelectCity = vi.fn<(iso2: string, city: string) => void>()
    const nation = selectedCity ? (cityIndex.get(selectedCity)?.iso2 ?? null) : selectedNation
    render(<GlobeSection summary={summary} selectedNation={nation} selectedCity={selectedCity} onSelectCity={onSelectCity} />)
    return { globe: await screen.findByTestId('globe-mock'), onSelectCity }
  }

  it('draws one home point at summary.home with one ring, and one point per city', async () => {
    const { globe } = await renderSection()
    expect(globe).toHaveAttribute('data-points', String(1 + summary.globe.points.length))
    expect(globe).toHaveAttribute('data-rings', '1')
    expect(passedPoints()[0]).toEqual({ kind: 'home', lat: summary.home.lat, lon: summary.home.lon })
    const cities = passedPoints().slice(1) as CityDatum[]
    expect(cities.map((c) => c.point.city)).toEqual(summary.globe.points.map((p) => p.city))
  })

  it('starts every arc at home and ends it at the point of its city', async () => {
    await renderSection()
    expect(passedArcs().length).toBeGreaterThan(0)
    for (const d of passedArcs()) {
      const p = cityIndex.get(d.arc.city)!
      expect([d.startLat, d.startLng]).toEqual([summary.home.lat, summary.home.lon])
      expect([d.endLat, d.endLng]).toEqual([p.lat, p.lon])
    }
  })

  it('draws the best arc of each city with all trips', async () => {
    const { globe } = await renderSection()
    const best = summary.globe.arcs.filter((a) => a.is_city_best)
    expect(passedArcs().map((d) => d.arc.key)).toEqual(best.map((a) => a.key))
    expect(globe).toHaveAttribute('data-arcs', String(best.length))
  })

  it('passes only arcs of the chosen trip type, at most one per city', async () => {
    const user = userEvent.setup()
    await renderSection()
    const type = summary.calendar.trip_types.find((t) => t.trip === 'break_8')!
    await user.click(screen.getByRole('radio', { name: type.label }))
    const keys = passedArcs().map((d) => d.arc)
    const withType = new Set(summary.globe.arcs.filter((a) => a.trip === 'break_8').map((a) => a.city))
    expect(keys.length).toBe(withType.size)
    expect(keys.every((a) => a.trip === 'break_8')).toBe(true)
    expect(new Set(keys.map((a) => a.city)).size).toBe(keys.length)
  })

  it('opens the nation of a clicked city point or arc', async () => {
    const { onSelectCity } = await renderSection()
    const city = passedPoints()[1] as CityDatum
    act(() => (globeProps().onPointClick as (d: object) => void)(city))
    expect(onSelectCity).toHaveBeenLastCalledWith(city.point.iso2, city.point.city)
    const arc = passedArcs()[0]
    act(() => (globeProps().onArcClick as (d: object) => void)(arc))
    expect(onSelectCity).toHaveBeenLastCalledWith(arc.arc.iso2, arc.arc.city)
    act(() => (globeProps().onPointClick as (d: object) => void)(passedPoints()[0]))
    expect(onSelectCity).toHaveBeenCalledTimes(2)
  })

  it('ends the best deals above the deal filter, and lets their list scroll in a low window', async () => {
    await renderSection()
    const box = screen.getByRole('heading', { name: 'Best deals' }).closest<HTMLElement>('.glass')!
    // top-16 is 4rem; the 5rem left at the bottom hold the deal filter.
    expect(box).toHaveClass('absolute', 'top-16', 'max-h-[calc(100%-9rem)]', 'flex-col', 'lg:flex')
    const list = within(box).getByRole('list')
    expect(list).toHaveClass('min-h-0', 'overflow-y-auto')
    expect(list.parentElement).toHaveClass('flex', 'min-h-0', 'flex-col')
  })

  it('highlights the trips of an opened nation, draws its border and flies there', async () => {
    await renderSection(null, 'JP')
    const stroke = globeProps().arcStroke as (d: object) => number | null
    expect(passedArcs().some((d) => d.arc.iso2 === 'JP')).toBe(true)
    for (const d of passedArcs()) expect(stroke(d)).toBe(d.arc.iso2 === 'JP' ? 0.5 : null)
    expect(globeProps().polygonsData).toMatchObject([{ properties: { name: 'Japan' } }])
    const { lat, lon } = summary.nations.find((n) => n.iso2 === 'JP')!.centroid
    expect(lastViewRef.current).toMatchObject({ lat, lng: lon })
  })

  it('says at a city beyond the limit which trip type it is too far for', async () => {
    const user = userEvent.setup()
    await renderSection()
    await user.click(screen.getByRole('radio', { name: 'Long weekend' }))
    const far = passedPoints().find((p) => p.kind === 'city' && !p.point.eligible.includes('long_weekend'))!
    expect((globeProps().pointLabel as (d: object) => string)(far)).toContain('Too far for: Long weekend')
  })

  it('adds a ping at the selected city', async () => {
    const { city, lat, lon } = summary.globe.points[0]
    const { globe } = await renderSection(city)
    expect(globe).toHaveAttribute('data-rings', '2')
    expect(lastViewRef.current).toMatchObject({ lat, lng: lon })
  })

  it('gives way to the best deals and a button that loads the page again when the graphics card drops it', async () => {
    vi.spyOn(console, 'error').mockImplementation(() => {})
    await renderSection()
    expect(screen.queryByTestId('deal-globe-fallback')).not.toBeInTheDocument()
    act(() => void globeCanvas.dispatchEvent(new Event('webglcontextlost')))
    const fallback = screen.getByTestId('deal-globe-fallback')
    expect(screen.queryByTestId('globe-mock')).not.toBeInTheDocument()
    expect(within(fallback).getByText('The 3D globe stopped')).toBeInTheDocument()
    expect(within(fallback).getByRole('heading', { name: 'Best deals' })).toBeInTheDocument()
    await userEvent.click(within(fallback).getByRole('button', { name: 'Try the globe again' }))
    expect(reloadPage).toHaveBeenCalledOnce()
  })
})

describe('DealGlobe accessors', () => {
  const home: HomeDatum = { kind: 'home', lat: summary.home.lat, lon: summary.home.lon }
  const cities: CityDatum[] = summary.globe.points.map((p) => ({ kind: 'city', point: p }))
  const byCity = arcsByCity(summary.globe.arcs)

  function renderGlobe({ trip = 'all', focusCity = null, reducedMotion = false }: { trip?: TripFilter; focusCity?: string | null; reducedMotion?: boolean }) {
    const arcs: ArcDatum[] = selectArcs(summary.globe.arcs, { trip, minDrop: 0 }).map((a: GlobeArc) => {
      const p = cityIndex.get(a.city)!
      return { arc: a, startLat: home.lat, startLng: home.lon, endLat: p.lat, endLng: p.lon }
    })
    const views = new Map<string, PointView>(summary.globe.points.map((p) => [p.city, pointView(p, byCity.get(p.city) ?? [], trip, 'deal')]))
    render(
      <DealGlobe
        width={800}
        height={600}
        home={home}
        cities={cities}
        arcs={arcs}
        pointViews={views}
        mode="deal"
        focusCity={focusCity}
        selectedCity={null}
        selectedNation={null}
        flyTo={null}
        autoRotate
        reducedMotion={reducedMotion}
        arcTooltip={(d) => `arc ${d.arc.key}`}
        pointTooltip={(d) => (d.kind === 'home' ? 'home' : `city ${d.point.city}`)}
        onHoverCity={() => {}}
        onSelectCity={() => {}}
      />,
    )
    return { arcs, views }
  }

  it('colors arcs from the data and makes the focused city arcs thick and animated', () => {
    const city = summary.globe.arcs.find((a) => a.status === 'VERIFIED' && a.is_city_best)!.city
    const { arcs } = renderGlobe({ focusCity: city })
    const color = globeProps().arcColor as Accessor<string[]>
    const stroke = globeProps().arcStroke as Accessor<number | null>
    const dash = globeProps().arcDashAnimateTime as Accessor<number>
    for (const d of arcs) {
      const [from, to] = color(d)
      expect(from).toMatch(/^rgba\(\d+,\d+,\d+,[\d.]+\)$/)
      expect(to).toMatch(/^rgba\(\d+,\d+,\d+,[\d.]+\)$/)
      expect(stroke(d)).toBe(d.arc.city === city ? 0.5 : null)
      expect(dash(d)).toBe(d.arc.city === city ? 2400 : 0)
    }
  })

  it('outlines the cities a trip filter does not look for and keeps them small', () => {
    const { views } = renderGlobe({ trip: 'long_weekend' })
    const tooFar = summary.globe.points.filter((p) => !p.eligible.includes('long_weekend'))
    expect(tooFar.length).toBeGreaterThan(0)
    expect(tooFar.every((p) => views.get(p.city)?.kind === 'not-eligible')).toBe(true)
    const hollows = globeProps().pathsData as Array<{ city: string }>
    expect(hollows.map((h) => h.city)).toEqual(tooFar.map((p) => p.city))
    const radius = globeProps().pointRadius as Accessor<number>
    const priced = cities.find((c) => views.get(c.point.city)?.kind === 'priced')!
    const outlined = cities.find((c) => c.point.city === tooFar[0].city)!
    expect(radius(outlined)).toBeLessThan(radius(priced))
  })

  it('outlines nothing with all trips and draws no ring under reduced motion', () => {
    renderGlobe({ reducedMotion: true })
    expect(globeProps().pathsData).toEqual([])
    expect(screen.getByTestId('globe-mock')).toHaveAttribute('data-rings', '0')
  })

  it('labels the home point and the cities through the tooltip callbacks', () => {
    renderGlobe({})
    const label = globeProps().pointLabel as Accessor<string>
    const points = globeProps().pointsData as PointDatum[]
    expect(label(points[0])).toBe('home')
    expect(label(points[1])).toBe(`city ${summary.globe.points[0].city}`)
  })
})
