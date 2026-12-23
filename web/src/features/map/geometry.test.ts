import { describe, expect, it } from 'vitest'
import type { TripTypeInfo } from '../../types/bundles'
import { loadSummary } from '../../test/fixtures'
import { type LabelBox, countryPath, mapPaths, pickTarget, placeLabels, projector, rangeRings, reachKm, ringRadius } from './geometry'

const summary = loadSummary()
const { home } = summary
const SIZE = 676
const CENTER = SIZE / 2
const EARTH_KM = 6371
const types = summary.calendar.trip_types
const distance = (x: number, y: number, a = CENTER, b = CENTER) => Math.hypot(x - a, y - b)

/** Great-circle distance in km. */
function km(a: { lat: number; lon: number }, b: { lat: number; lon: number }): number {
  const rad = Math.PI / 180
  const h =
    Math.sin(((b.lat - a.lat) * rad) / 2) ** 2 +
    Math.cos(a.lat * rad) * Math.cos(b.lat * rad) * Math.sin(((b.lon - a.lon) * rad) / 2) ** 2
  return 2 * EARTH_KM * Math.asin(Math.sqrt(h))
}

describe('the range map', () => {
  it('has home in the middle and every watched city inside its edge', () => {
    const project = projector(home, SIZE)
    const [hx, hy] = project(home)
    expect(hx).toBeCloseTo(CENTER)
    expect(hy).toBeCloseTo(CENTER)
    const outside = summary.globe.points.filter((p) => distance(...project(p)) >= CENTER)
    expect(outside.map((p) => p.city)).toEqual([])
  })

  it('draws a city as far from the middle as it is from home', () => {
    const project = projector(home, SIZE)
    const misplaced = summary.globe.points.filter((p) => Math.abs(distance(...project(p)) - ringRadius(km(home, p), SIZE)) > 0.5)
    expect(misplaced.map((p) => p.city)).toEqual([])
  })

  it('has north up', () => {
    const [x, y] = projector(home, SIZE)({ lat: home.lat + 20, lon: home.lon })
    expect(x).toBeCloseTo(CENTER)
    expect(y).toBeLessThan(CENTER)
  })

  it('draws land, borders and the shape of a nation, and no shape for one too small for the map data', () => {
    const { land, borders } = mapPaths(home, SIZE)
    expect(land).toMatch(/^M[\d.]+,[\d.]+/)
    expect(borders.length).toBeGreaterThan(1000)
    expect(countryPath(home, SIZE, 'JM')).toMatch(/^M/)
    expect(countryPath(home, SIZE, 'MC')).toBeNull()
    expect(countryPath(home, SIZE, null)).toBeNull()
  })
})

describe('the reach of a trip type', () => {
  it('is the distance whose shortest travel time is the limit', () => {
    // skywatch/trips.py: 0.4 h plus the distance at 900 km/h.
    expect(reachKm(360)).toBeCloseTo(5040)
    expect(reachKm(600)).toBeCloseTo(8640)
    expect(reachKm(20)).toBe(0)
  })

  it('separates the cities a type is looked for from the others, within the spread of the home airports', () => {
    const limit = reachKm(types.find((t) => t.trip === 'long_weekend')!.max_travel_minutes!)
    const wrong = summary.globe.points.filter((p) => {
      const away = km(home, p)
      return Math.abs(away - limit) > 250 && p.eligible.includes('long_weekend') !== away < limit
    })
    expect(wrong.map((p) => p.city)).toEqual([])
  })

  it('has one ring per trip type, the widest first, and ends at the edge of the map', () => {
    const rings = rangeRings(types, SIZE)
    expect(rings.map((r) => [r.trip, r.hours])).toEqual([['break_11', '24 h'], ['break_8', '10 h'], ['long_weekend', '6 h']])
    expect(rings[0].radius).toBe(CENTER)
    expect(rings[1].radius).toBeCloseTo(ringRadius(8640, SIZE))
    expect(rings[2].radius).toBeCloseTo(ringRadius(5040, SIZE))
  })

  it('leaves out a type that is switched off, and gives one without a limit the whole map', () => {
    const change = (trip: string, patch: Partial<TripTypeInfo>) => types.map((t) => (t.trip === trip ? { ...t, ...patch } : t))
    expect(rangeRings(change('break_8', { enabled: false }), SIZE).map((r) => r.trip)).toEqual(['break_11', 'long_weekend'])
    expect(rangeRings(change('break_11', { max_travel_minutes: null }), SIZE)[0]).toMatchObject({ trip: 'break_11', hours: null, radius: CENTER })
  })
})

describe('the labels of the map', () => {
  const overlap = (a: LabelBox, b: LabelBox) => a.left < b.left + b.width && b.left < a.left + a.width && a.top < b.top + b.height && b.top < a.top + a.height

  it.each([676, 568, 343])('stay on the map and apart from each other at %i px', (size) => {
    const project = projector(home, size)
    const dots = summary.globe.points.map((p) => {
      const [x, y] = project(p)
      return { city: p.city, x, y, text: `${p.city_name} $1,234` }
    })
    const labels = placeLabels(dots.slice(0, 40), { size, dots, taken: [] })
    expect(labels.length).toBeGreaterThan(3)
    labels.forEach((l, i) => {
      expect(l.left).toBeGreaterThanOrEqual(0)
      expect(l.left + l.width).toBeLessThanOrEqual(size)
      expect(l.top).toBeGreaterThanOrEqual(0)
      expect(l.top + l.height).toBeLessThanOrEqual(size)
      for (const other of labels.slice(i + 1)) expect(overlap(l, other), `${l.text} and ${other.text}`).toBe(false)
    })
  })

  it('points away from home, or to the other side when that is taken', () => {
    const right = { city: 'AAA', x: 400, y: 200, text: 'Aville $300' }
    const frame = { size: SIZE, dots: [right], taken: [] }
    const [label] = placeLabels([right], frame)
    expect(label.left).toBeGreaterThan(right.x)
    expect(label.side).toBe('right')
    const [moved] = placeLabels([right], { ...frame, taken: [{ left: 405, top: 190, width: 80, height: 20 }] })
    expect(moved.left + moved.width).toBeLessThan(right.x)
    expect(moved.side).toBe('left')
    const [west] = placeLabels([{ ...right, x: 200 }], { ...frame, dots: [] })
    expect(west.left + west.width).toBeLessThan(200)
  })

  it('leaves out a label that would cover many cities, unless it must stay', () => {
    const dot = { city: 'AAA', x: 400, y: 200, text: 'Aville $300' }
    const crowd = Array.from({ length: 24 }, (_, i) => ({ city: `C${i}`, x: 300 + 9 * i, y: 200, text: '' }))
    expect(placeLabels([dot], { size: SIZE, dots: crowd, taken: [] })).toEqual([])
    expect(placeLabels([{ ...dot, always: true }], { size: SIZE, dots: crowd, taken: [] })).toHaveLength(1)
  })
})

describe('what the pointer is on', () => {
  const near = { city: 'AAA', x: 400, y: 300 }
  const next = { city: 'BBB', x: 408, y: 300 }
  const far = { city: 'CCC', x: 600, y: CENTER }
  const targets = { home: { x: CENTER, y: CENTER }, cities: [near, next, far], routes: [near, far] }

  it('is the nearest city within reach of a finger or a pointer', () => {
    expect(pickTarget(402, 301, targets)).toEqual({ kind: 'city', city: 'AAA' })
    expect(pickTarget(405, 300, targets)).toEqual({ kind: 'city', city: 'BBB' })
    expect(pickTarget(400, 288, targets)).toBeNull()
  })

  it('is the city of the nearest route when no city is close, but not where all routes start', () => {
    expect(pickTarget(500, CENTER + 3, targets)).toEqual({ kind: 'city', city: 'CCC' })
    expect(pickTarget(500, CENTER + 9, targets)).toBeNull()
    expect(pickTarget(CENTER + 14, CENTER + 1, targets)).toBeNull()
  })

  it('is home in the middle', () => {
    expect(pickTarget(CENTER + 4, CENTER, targets)).toEqual({ kind: 'home' })
  })
})
