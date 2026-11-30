import { describe, expect, it } from 'vitest'
import { DEFAULT_ROUTE, buildHash, parseHash, routesEqual } from './router'

describe('parseHash', () => {
  it('parses #nation/{ISO2} and #/nation/{ISO2}', () => {
    expect(parseHash('#nation/JP')).toEqual({ view: 'globe', nation: 'JP', city: null })
    expect(parseHash('#/nation/JP')).toEqual({ view: 'globe', nation: 'JP', city: null })
  })

  it('normalizes case and accepts an optional city code', () => {
    expect(parseHash('#nation/mc')).toEqual({ view: 'globe', nation: 'MC', city: null })
    expect(parseHash('#nation/jp/tyo')).toEqual({ view: 'globe', nation: 'JP', city: 'TYO' })
    expect(parseHash('#/nation/AD/BCN/')).toEqual({ view: 'globe', nation: 'AD', city: 'BCN' })
  })

  it('parses #telemetry and #/telemetry', () => {
    expect(parseHash('#telemetry')).toEqual({ view: 'telemetry', nation: null, city: null })
    expect(parseHash('#/telemetry')).toEqual({ view: 'telemetry', nation: null, city: null })
  })

  it('falls back to the default view for empty or unknown hashes', () => {
    for (const h of ['', '#', '#/', '#globe', '#nation', '#nation/', '#nation/JPN', '#nation/1A', '#unknown/xx', undefined, null]) {
      expect(parseHash(h)).toEqual(DEFAULT_ROUTE)
    }
  })

  it('ignores a malformed city segment but keeps the nation', () => {
    expect(parseHash('#nation/JP/TOKYO')).toEqual({ view: 'globe', nation: 'JP', city: null })
  })

  it('decodes percent-encoding', () => {
    expect(parseHash('#%2Fnation%2FFR')).toEqual({ view: 'globe', nation: 'FR', city: null })
  })
})

describe('buildHash', () => {
  it('round-trips through parseHash', () => {
    const routes = [
      { view: 'globe' as const, nation: 'JP', city: null },
      { view: 'globe' as const, nation: 'JP', city: 'TYO' },
      { view: 'telemetry' as const, nation: null, city: null },
    ]
    for (const r of routes) expect(routesEqual(parseHash(buildHash(r)), r)).toBe(true)
  })

  it('emits the deep-link format the Python alerts use', () => {
    expect(buildHash({ view: 'globe', nation: 'MC', city: null })).toBe('#nation/MC')
    expect(buildHash(DEFAULT_ROUTE)).toBe('')
  })
})
