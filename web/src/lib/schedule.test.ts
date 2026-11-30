import { describe, expect, it } from 'vitest'
import { isStale, nextCronRun, parseCron } from './schedule'

describe('cron schedule (UTC)', () => {
  it('parses the SkyWatch cron', () => {
    expect(parseCron('0 */6 * * *')).toEqual({ minute: 0, everyHours: 6 })
    expect(parseCron('15 */4 * * *')).toEqual({ minute: 15, everyHours: 4 })
    expect(parseCron('garbage', 6)).toEqual({ minute: 0, everyHours: 6 })
    expect(parseCron(null, 12)).toEqual({ minute: 0, everyHours: 12 })
  })

  it('finds the next 6-hour slot strictly after now', () => {
    const slot = parseCron('0 */6 * * *')
    const at = (iso: string) => new Date(nextCronRun(Date.parse(iso), slot)).toISOString()
    expect(at('2026-11-30T06:15:04Z')).toBe('2026-11-30T12:00:00.000Z')
    expect(at('2026-11-30T12:00:00Z')).toBe('2026-11-30T18:00:00.000Z')
    expect(at('2026-11-30T23:59:59Z')).toBe('2026-12-01T00:00:00.000Z')
    expect(at('2026-12-31T19:00:00Z')).toBe('2027-01-01T00:00:00.000Z')
  })

  it('handles hour steps that do not divide 24', () => {
    const slot = parseCron('0 */5 * * *')
    expect(new Date(nextCronRun(Date.parse('2026-11-30T21:00:00Z'), slot)).toISOString()).toBe('2026-12-01T00:00:00.000Z')
  })

  it('flags STALE after 2 x cadence (§15)', () => {
    const now = Date.parse('2026-11-30T20:00:00Z')
    expect(isStale('2026-11-30T08:00:01Z', now, 6)).toBe(false)
    expect(isStale('2026-11-30T07:59:59Z', now, 6)).toBe(true)
    expect(isStale(null, now, 6)).toBe(true)
  })
})
