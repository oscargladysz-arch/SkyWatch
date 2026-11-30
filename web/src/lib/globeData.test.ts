import { describe, expect, it } from 'vitest'
import { loadSummary } from '../test/fixtures'
import { WARMING_COLOR } from './colors'
import { arcGradient, arcsByCity, passesDealFilter, pointView, selectArcs } from './globeData'

const summary = loadSummary()
const arcs = summary.globe.arcs

describe('globe clutter control', () => {
  it('ALL origins draws exactly one arc per city with fares (is_city_best)', () => {
    const drawn = selectArcs(arcs, { origin: 'ALL', minDrop: 0, focusCity: null })
    const cities = new Set(arcs.map((a) => a.city))
    expect(drawn.every((a) => a.is_city_best)).toBe(true)
    expect(new Set(drawn.map((a) => a.city)).size).toBe(drawn.length)
    expect(drawn.length).toBe(cities.size)
  })

  it('a single origin draws every arc from that airport', () => {
    for (const o of summary.settings.origins) {
      const drawn = selectArcs(arcs, { origin: o, minDrop: 0, focusCity: null })
      expect(drawn.length).toBe(arcs.filter((a) => a.origin === o).length)
      expect(drawn.every((a) => a.origin === o)).toBe(true)
    }
  })

  it('a focused city reveals all of its airport arcs', () => {
    const byCity = arcsByCity(arcs)
    const [city, cityArcs] = [...byCity.entries()].sort((a, b) => b[1].length - a[1].length)[0]
    const drawn = selectArcs(arcs, { origin: 'ALL', minDrop: 0, focusCity: city })
    expect(drawn.filter((a) => a.city === city)).toHaveLength(cityArcs.length)
    expect(cityArcs.length).toBeLessThanOrEqual(6)
  })

  it('the deal slider keeps only VERIFIED arcs at or above the drop', () => {
    const drawn = selectArcs(arcs, { origin: 'JFK', minDrop: 20, focusCity: null })
    expect(drawn.every((a) => a.status === 'VERIFIED' && (a.drop_pct ?? -Infinity) >= 20)).toBe(true)
    expect(passesDealFilter({ status: 'WARMING_UP', drop_pct: null }, 5)).toBe(false)
    expect(passesDealFilter({ status: 'WARMING_UP', drop_pct: null }, 0)).toBe(true)
  })
})

describe('colors on the globe', () => {
  const warming = arcs.find((a) => a.status === 'WARMING_UP' && a.provisional_color)
  const verified = arcs.find((a) => a.status === 'VERIFIED' && a.color)
  const byCity = arcsByCity(arcs)
  const partial = [...byCity.entries()].find(([, list]) => list.length < summary.settings.origins.length)

  it.runIf(warming !== undefined)('strict mode mutes warming routes; preview uses provisional_color', () => {
    const w = warming!
    expect(arcGradient(w, 'strict', 'normal')[1]).toContain(hexToRgb(WARMING_COLOR))
    expect(arcGradient(w, 'preview', 'normal')[1]).toContain(hexToRgb(w.provisional_color!))
  })

  it.runIf(verified !== undefined)('verified routes use their exported gradient color', () => {
    expect(arcGradient(verified!, 'strict', 'focus')[1]).toBe(`rgba(${hexToRgb(verified!.color!)},1)`)
  })

  it('ALL-origins points represent the city-best route', () => {
    for (const list of byCity.values()) expect(pointView(list, 'ALL', 0, 'strict').arc?.is_city_best).toBe(true)
  })

  it.runIf(partial !== undefined)('a filtered origin without a fare shows the city as no-data', () => {
    const [city, list] = partial!
    const missing = summary.settings.origins.find((o) => !list.some((a) => a.origin === o))!
    expect(pointView(byCity.get(city), missing, 0, 'strict')).toMatchObject({ status: 'NO_DATA', active: false })
  })
})

function hexToRgb(hex: string): string {
  const h = hex.replace('#', '')
  return [0, 2, 4].map((i) => parseInt(h.slice(i, i + 2), 16)).join(',')
}
