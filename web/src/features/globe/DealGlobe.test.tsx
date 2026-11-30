import { render, screen } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import { lastGlobePropsRef } from '../../test/globeMock'
import { loadSummary } from '../../test/fixtures'
import { arcsByCity, pointView, selectArcs } from '../../lib/globeData'
import type { PointView } from '../../lib/globeData'
import DealGlobe, { type ArcDatum, type CityDatum, type HubDatum } from './DealGlobe'

const summary = loadSummary()

function setup(focusCity: string | null = null) {
  const cityIndex = new Map(summary.globe.points.map((p) => [p.city, p]))
  const originAt = new Map(summary.origins.map((o) => [o.iata, o]))
  const arcs: ArcDatum[] = selectArcs(summary.globe.arcs, { origin: 'ALL', minDrop: 0, focusCity }).map((a) => {
    const o = originAt.get(a.origin)!
    const p = cityIndex.get(a.city)!
    return { arc: a, startLat: o.lat, startLng: o.lon, endLat: p.lat, endLng: p.lon }
  })
  const byCity = arcsByCity(summary.globe.arcs)
  const views = new Map<string, PointView>(summary.globe.points.map((p) => [p.city, pointView(byCity.get(p.city), 'ALL', 0, 'strict')]))
  const hubs: HubDatum[] = summary.origins.map((o) => ({ kind: 'hub', origin: o }))
  const cities: CityDatum[] = summary.globe.points.map((p) => ({ kind: 'city', point: p }))
  const onSelectCity = vi.fn<(iso2: string, city: string) => void>()
  const onSelectHub = vi.fn<(origin: string) => void>()
  render(
    <DealGlobe
      width={800}
      height={600}
      hubs={hubs}
      cities={cities}
      arcs={arcs}
      pointViews={views}
      mode="strict"
      focusCity={focusCity}
      selectedCity={focusCity}
      selectedNation={focusCity ? (cityIndex.get(focusCity)?.iso2 ?? null) : null}
      flyTo={null}
      originFilter="ALL"
      autoRotate
      reducedMotion={false}
      arcTooltip={(d) => `arc ${d.arc.key}`}
      pointTooltip={(d) => (d.kind === 'hub' ? `hub ${d.origin.iata}` : `city ${d.point.city}`)}
      onHoverCity={() => {}}
      onSelectCity={onSelectCity}
      onSelectHub={onSelectHub}
    />,
  )
  return { arcs, onSelectCity, onSelectHub }
}

type Accessor<T> = (d: object) => T

describe('DealGlobe (react-globe.gl mocked)', () => {
  it('feeds the globe 6 hub beacons, one point per city and the selected arcs', () => {
    const { arcs } = setup()
    const globe = screen.getByTestId('globe-mock')
    expect(screen.getByTestId('deal-globe')).toContainElement(globe)
    expect(globe).toHaveAttribute('data-arcs', String(arcs.length))
    expect(globe).toHaveAttribute('data-points', String(6 + summary.globe.points.length))
    const props = lastGlobePropsRef.current!
    expect((props.ringsData as unknown[]).length).toBe(6)
  })

  it('colors arcs from the data and makes the focused city arcs thick and animated', () => {
    const city = summary.globe.arcs.find((a) => a.status === 'VERIFIED')!.city
    const { arcs } = setup(city)
    const props = lastGlobePropsRef.current!
    const color = props.arcColor as Accessor<string[]>
    const stroke = props.arcStroke as Accessor<number | null>
    const dash = props.arcDashAnimateTime as Accessor<number>
    for (const d of arcs) {
      const [from, to] = color(d)
      expect(from).toMatch(/^rgba\(\d+,\d+,\d+,[\d.]+\)$/)
      expect(to).toMatch(/^rgba\(\d+,\d+,\d+,[\d.]+\)$/)
      expect(stroke(d)).toBe(d.arc.city === city ? 0.5 : null)
      expect(dash(d)).toBe(d.arc.city === city ? 2400 : 0)
    }
  })

  it('routes clicks: arcs and cities open the drill-down, hubs filter by origin', () => {
    const { arcs, onSelectCity, onSelectHub } = setup()
    const props = lastGlobePropsRef.current!
    ;(props.onArcClick as (d: object) => void)(arcs[0])
    expect(onSelectCity).toHaveBeenCalledWith(arcs[0].arc.iso2, arcs[0].arc.city)
    const points = props.pointsData as Array<{ kind: string }>
    ;(props.onPointClick as (d: object) => void)(points[0])
    expect(onSelectHub).toHaveBeenCalledWith(summary.origins[0].iata)
    expect((props.pointLabel as Accessor<string>)(points[0])).toBe(`hub ${summary.origins[0].iata}`)
  })
})
