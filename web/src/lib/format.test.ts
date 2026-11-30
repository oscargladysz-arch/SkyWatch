import { describe, expect, it } from 'vitest'
import {
  escapeHtml,
  formatCountdown,
  formatDay,
  formatDuration,
  formatLatency,
  formatPct,
  formatPriceDelta,
  formatRelative,
  formatStops,
  formatTrip,
  formatUsd,
  formatUtc,
  parseCalendarDate,
} from './format'

describe('calendar dates (no timezone shifting)', () => {
  it('runs in a timezone far from UTC', () => {
    // vite.config.ts sets TZ=Pacific/Honolulu for tests (UTC-10): naive Date parsing would shift days.
    expect(new Date('2027-05-14').getDate()).toBe(13)
  })

  it('formats YYYY-MM-DD as the calendar day it names', () => {
    expect(formatDay('2027-05-14')).toBe('Fri May 14')
    expect(formatDay('2026-05-14')).toBe('Thu May 14')
    expect(formatDay('2027-01-01')).toBe('Fri Jan 1')
    expect(formatDay('2028-02-29')).toBe('Tue Feb 29')
  })

  it('takes the date part of ISO timestamps as written', () => {
    expect(formatDay('2027-01-14T19:35:00-05:00')).toBe('Thu Jan 14')
  })

  it('rejects malformed values', () => {
    expect(parseCalendarDate('14/05/2027')).toBeNull()
    expect(parseCalendarDate('2027-13-01')).toBeNull()
    expect(formatDay(null)).toBe('—')
  })

  it('formats a long-weekend trip like the brief', () => {
    expect(formatTrip('2026-05-14', '2026-05-18', 4)).toBe('Thu May 14 – Mon May 18 · 4n')
  })
})

describe('numbers', () => {
  it('formats currency without cents', () => {
    expect(formatUsd(740)).toBe('$740')
    expect(formatUsd(1234.4)).toBe('$1,234')
    expect(formatUsd(null)).toBe('—')
  })

  it('shows price change versus median (drop_pct positive = cheaper)', () => {
    expect(formatPriceDelta(27.3)).toBe('−27%')
    expect(formatPriceDelta(-14)).toBe('+14%')
    expect(formatPriceDelta(0)).toBe('0%')
    expect(formatPriceDelta(4.5)).toBe('−5%')
    expect(formatPriceDelta(-0.4)).toBe('0%')
  })

  it('formats percentages, latency and durations', () => {
    expect(formatPct(99.7)).toBe('99.7%')
    expect(formatPct(100)).toBe('100%')
    expect(formatLatency(412.4)).toBe('412 ms')
    expect(formatLatency(1180)).toBe('1.18 s')
    expect(formatLatency(12_400)).toBe('12.4 s')
    expect(formatDuration(221)).toBe('3m 41s')
    expect(formatDuration(42)).toBe('42s')
    expect(formatDuration(3720)).toBe('1h 02m')
    expect(formatStops(0)).toBe('Nonstop')
    expect(formatStops(1)).toBe('1 stop')
    expect(formatStops(2)).toBe('2 stops')
  })
})

describe('time', () => {
  const now = Date.parse('2026-11-30T08:30:00Z')

  it('formats relative times', () => {
    expect(formatRelative('2026-11-30T08:29:40Z', now)).toBe('just now')
    expect(formatRelative('2026-11-30T06:16:00Z', now)).toBe('2h 14m ago')
    expect(formatRelative('2026-11-27T04:30:00Z', now)).toBe('3d 4h ago')
    expect(formatRelative('2026-11-30T08:35:00Z', now)).toBe('in 5m')
    expect(formatRelative(null, now)).toBe('—')
  })

  it('formats UTC instants and countdowns', () => {
    expect(formatUtc('2026-11-30T06:15:04Z')).toBe('Nov 30 06:15 UTC')
    expect(formatCountdown(3 * 3600_000 + 12 * 60_000 + 45_000)).toBe('03:12:45')
    expect(formatCountdown(-5)).toBe('00:00:00')
  })

  it('escapes HTML for globe tooltips', () => {
    expect(escapeHtml(`<b>"Côte d'Ivoire" & co</b>`)).toBe('&lt;b&gt;&quot;Côte d&#39;Ivoire&quot; &amp; co&lt;/b&gt;')
  })
})
