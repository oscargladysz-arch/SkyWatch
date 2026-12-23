import { geoDistance } from 'd3-geo'
import { describe, expect, it } from 'vitest'
import type { LatLon } from '../../types/bundles'
import { loadSummary } from '../../test/fixtures'
import { apart, routeHeight } from './space'

const { home, globe } = loadSummary()
const angle = (a: LatLon, b: LatLon) => geoDistance([a.lon, a.lat], [b.lon, b.lat])

/**
 * How far the middle of a route is from the center of the globe (radius 1). globe.gl draws a cubic curve with its two
 * inner points over the first and the third quarter of the way, at one and a half times the height.
 */
const middle = (theta: number, height: number) => 0.25 * Math.cos(theta / 2) + 0.75 * (1 + 1.5 * height) * Math.cos(theta / 4)

describe('routeHeight', () => {
  it('lifts the middle of every route just above the ground, so that the route is not cut off by the globe', () => {
    const middles = globe.points.map((p) => middle(angle(home, p), routeHeight(home, p)))
    expect(Math.min(...middles)).toBeGreaterThan(1.01)
    expect(Math.max(...middles)).toBeLessThan(1.04)
  })
})

describe('apart', () => {
  const at = (id: string, lat: number, lon: number) => ({ id, lat, lon })
  const ids = (places: Array<{ id: string }>) => places.map((p) => p.id)

  it('keeps the places whose names have room, the first ones first', () => {
    expect(ids(apart([at('Tirana', 41, 20), at('Rome', 42, 12), at('Nairobi', -1, 37), at('Oslo', 60, 11)]))).toEqual(['Tirana', 'Nairobi', 'Oslo'])
  })

  it('measures across the date line', () => {
    expect(ids(apart([at('Suva', -18, 178), at('Apia', -17, -172)]))).toEqual(['Suva'])
  })
})
