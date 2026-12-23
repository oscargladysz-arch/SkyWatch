import { afterEach, describe, expect, it, vi } from 'vitest'
import {
  formatAge,
  formatAgeShort,
  formatCalendarDay,
  formatClock,
  formatDateRange,
  formatDates,
  formatDay,
  formatDayOffset,
  formatDuration,
  formatHours,
  formatInt,
  formatKm,
  formatLatency,
  formatMinutes,
  formatPct,
  formatPriceDelta,
  formatPriceDeltaShort,
  formatPriceDeltaPrecise,
  formatRelative,
  formatSeconds,
  formatTrip,
  formatUsd,
  formatUtc,
  formatUtcDay,
  formatUtcTime,
  numberWord,
  parseCalendarDate,
  plural,
} from './format'

describe('calendar dates (no timezone shifting)', () => {
  afterEach(() => {
    vi.unstubAllEnvs()
  })

  it('names the same day east of UTC', () => {
    vi.stubEnv('TZ', 'Asia/Tokyo')
    expect(new Date(2027, 4, 14).getUTCDate()).toBe(13)
    expect(formatCalendarDay('2027-05-14')).toBe('Fri May 14, 2027')
  })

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
    expect(parseCalendarDate('2027-02-30')).toBeNull()
    expect(formatDay(null)).toBe('n/a')
    expect(formatCalendarDay('soon')).toBe('n/a')
  })

  it('formats a trip with its days', () => {
    expect(formatTrip('2027-06-03', '2027-06-06', 4)).toBe('Thu Jun 3 to Sun Jun 6, 4 days')
    expect(formatTrip('2027-03-05', '2027-03-12', 8)).toBe('Fri Mar 5 to Fri Mar 12, 8 days')
    expect(formatDateRange('2027-06-10', '2027-06-13')).toBe('Thu Jun 10 to Sun Jun 13')
  })

  it('names the month once in a short range that stays in it', () => {
    expect(formatDates('2027-03-04', '2027-03-14')).toBe('Mar 4 to 14')
    expect(formatDates('2027-05-24', '2027-06-11')).toBe('May 24 to Jun 11')
    expect(formatDates('2026-12-30', '2027-01-06')).toBe('Dec 30 to Jan 6')
    expect(formatDates('2027-03-04', 'soon')).toBe('n/a')
  })

  it('formats a calendar day with the year', () => {
    expect(formatCalendarDay('2027-03-04')).toBe('Thu Mar 4, 2027')
    expect(formatCalendarDay('2026-12-08', false)).toBe('Dec 8, 2026')
  })
})

describe('times of a flight, local to its airports', () => {
  afterEach(() => {
    vi.unstubAllEnvs()
  })

  it('shows the clock as written', () => {
    expect(formatClock('2027-06-03T23:10')).toBe('11:10 PM')
    expect(formatClock('2027-06-04T08:55')).toBe('8:55 AM')
    expect(formatClock('2027-06-04T00:05')).toBe('12:05 AM')
    expect(formatClock('2027-06-04T12:00')).toBe('12:00 PM')
    expect(formatClock('2027-06-04T13:09')).toBe('1:09 PM')
  })

  it('shows "n/a" for a value without a time', () => {
    expect(formatClock('2027-06-04')).toBe('n/a')
    expect(formatClock('2027-06-04T24:00')).toBe('n/a')
    expect(formatClock('soon')).toBe('n/a')
  })

  it('counts the dates between take-off and landing', () => {
    expect(formatDayOffset('2027-06-03T08:25', '2027-06-03T17:35')).toBe('')
    expect(formatDayOffset('2027-06-03T23:10', '2027-06-04T08:55')).toBe(' +1')
    expect(formatDayOffset('2027-05-31T23:55', '2027-06-01T00:05')).toBe(' +1')
    expect(formatDayOffset('2026-12-30T21:00', '2027-01-01T07:45')).toBe(' +2')
    expect(formatDayOffset('2027-03-13T01:05', '2027-03-12T22:40')).toBe(' −1')
  })

  it('knows no clock change, also where the reader has one', () => {
    vi.stubEnv('TZ', 'America/New_York')
    // On March 14, 2027 New York has no 2:30 AM, and November 7 has 25 hours.
    expect(new Date('2027-03-14T02:30').getHours()).toBe(3)
    expect(formatClock('2027-03-14T02:30')).toBe('2:30 AM')
    expect(formatDayOffset('2027-03-14T21:00', '2027-03-15T09:30')).toBe(' +1')
    expect(formatDayOffset('2027-11-07T21:00', '2027-11-08T09:30')).toBe(' +1')
  })
})

describe('counts in texts', () => {
  it('puts the singular after 1 and the plural after any other count', () => {
    expect(plural(1, 'trip')).toBe('1 trip')
    expect(plural(0, 'trip')).toBe('0 trips')
    expect(plural(2, 'day')).toBe('2 days')
    expect(plural(3, 'entry', 'entries')).toBe('3 entries')
    expect(plural(1, 'entry', 'entries')).toBe('1 entry')
  })

  it('writes counts from one to ten as words', () => {
    expect(numberWord(1)).toBe('one')
    expect(numberWord(6)).toBe('six')
    expect(numberWord(10)).toBe('ten')
    expect(numberWord(11)).toBe('11')
    expect(numberWord(0)).toBe('0')
  })
})

describe('numbers', () => {
  it('formats currency without cents', () => {
    expect(formatUsd(740)).toBe('$740')
    expect(formatUsd(1234.4)).toBe('$1,234')
    expect(formatUsd(null)).toBe('n/a')
  })

  it('formats whole numbers and distances', () => {
    expect(formatInt(1986.4)).toBe('1,986')
    expect(formatInt(undefined)).toBe('n/a')
    expect(formatKm(4198.6)).toBe('4,199 km')
    expect(formatKm(null)).toBe('n/a')
  })

  it('shows the price against the usual price (drop_pct positive = cheaper)', () => {
    expect(formatPriceDelta(27.3)).toBe('27% below usual')
    expect(formatPriceDelta(-14)).toBe('14% above usual')
    expect(formatPriceDelta(0)).toBe('At the usual price')
    expect(formatPriceDelta(4.5)).toBe('5% below usual')
    expect(formatPriceDelta(-0.4)).toBe('At the usual price')
    expect(formatPriceDeltaShort(27.3)).toBe('27% below')
    expect(formatPriceDeltaShort(-14)).toBe('14% above')
    expect(formatPriceDeltaShort(0.4)).toBe('At usual')
    expect(formatPriceDeltaPrecise(26.2, 458)).toBe('26.2% below the usual price of $458')
    expect(formatPriceDeltaPrecise(-12, 1234)).toBe('12.0% above the usual price of $1,234')
    expect(formatPriceDeltaPrecise(26.2)).toBe('26.2% below the usual price')
    expect(formatPriceDeltaPrecise(0, 458)).toBe('At the usual price of $458')
  })

  it('formats percentages and latency', () => {
    expect(formatPct(99.7)).toBe('99.7%')
    expect(formatPct(100)).toBe('100%')
    expect(formatPct(Number.NaN)).toBe('n/a')
    expect(formatLatency(412.4)).toBe('412 ms')
    expect(formatLatency(999.6)).toBe('1.0 s')
    expect(formatLatency(8190)).toBe('8.2 s')
    expect(formatLatency(12_400)).toBe('12.4 s')
    expect(formatLatency(null)).toBe('n/a')
  })

  it('writes how long a run took', () => {
    expect(formatSeconds(0)).toBe('0 s')
    expect(formatSeconds(45.4)).toBe('45 s')
    expect(formatSeconds(59.6)).toBe('1 min')
    expect(formatSeconds(120)).toBe('2 min')
    expect(formatSeconds(985)).toBe('16 min 25 s')
    expect(formatSeconds(3725)).toBe('1 h 2 min')
    expect(formatSeconds(null)).toBe('n/a')
  })

  it('formats travel times', () => {
    expect(formatMinutes(360)).toBe('6 h')
    expect(formatMinutes(405)).toBe('6 h 45 min')
    expect(formatMinutes(600)).toBe('10 h')
    expect(formatMinutes(645)).toBe('10 h 45 min')
    expect(formatMinutes(45)).toBe('45 min')
    expect(formatMinutes(747)).toBe('12 h 27 min')
    expect(formatMinutes(null)).toBe('n/a')
  })

  it('writes a time limit in days, or in hours when it has no whole days', () => {
    expect(formatDuration(168)).toBe('7 days')
    expect(formatDuration(24)).toBe('1 day')
    expect(formatDuration(36)).toBe('36 hours')
    expect(formatDuration(1)).toBe('1 hour')
  })

  it('formats the median age of prices in hours, then days', () => {
    expect(formatHours(0)).toBe('0 h')
    expect(formatHours(5.25)).toBe('5.3 h')
    expect(formatHours(47.9)).toBe('47.9 h')
    expect(formatHours(296)).toBe('12.3 days')
    expect(formatHours(48)).toBe('2.0 days')
    expect(formatHours(null)).toBe('n/a')
  })
})

describe('time', () => {
  const now = Date.parse('2026-11-30T08:30:00Z')

  it('formats relative times', () => {
    expect(formatRelative('2026-11-30T08:29:40Z', now)).toBe('just now')
    expect(formatRelative('2026-11-30T06:16:00Z', now)).toBe('2 h 14 min ago')
    expect(formatRelative('2026-11-27T04:30:00Z', now)).toBe('3 d 4 h ago')
    expect(formatRelative('2026-11-30T08:35:00Z', now)).toBe('in 5 min')
    expect(formatRelative('2026-11-30T07:44:00Z', now)).toBe('46 min ago')
    expect(formatRelative('2026-11-30T06:30:00Z', now)).toBe('2 h ago')
    expect(formatRelative(null, now)).toBe('n/a')
  })

  it('formats the age of a price, floored', () => {
    const ago = (ms: number) => new Date(now - ms).toISOString()
    const HOUR = 3_600_000
    expect(formatAge(ago(30 * 60_000), now)).toBe('within the last hour')
    expect(formatAge(ago(HOUR), now)).toBe('1 hour ago')
    expect(formatAge(ago(5 * HOUR), now)).toBe('5 hours ago')
    expect(formatAge(ago(24 * HOUR), now)).toBe('1 day ago')
    expect(formatAge(ago((2 * 24 + 17) * HOUR), now)).toBe('2 days ago')
    expect(formatAge(ago((14 * 24 + 9) * HOUR), now)).toBe('2 weeks ago')
    expect(formatAge(ago(21 * 24 * HOUR), now)).toBe('3 weeks ago')
    expect(formatAge(ago(-HOUR), now)).toBe('within the last hour')
    expect(formatAge(undefined, now)).toBe('n/a')
  })

  it('formats the age of a price in short, in the same steps', () => {
    const ago = (ms: number) => new Date(now - ms).toISOString()
    const HOUR = 3_600_000
    expect(formatAgeShort(ago(30 * 60_000), now)).toBe('under 1 h ago')
    expect(formatAgeShort(ago(HOUR), now)).toBe('1 h ago')
    expect(formatAgeShort(ago(23.9 * HOUR), now)).toBe('23 h ago')
    expect(formatAgeShort(ago(24 * HOUR), now)).toBe('1 d ago')
    expect(formatAgeShort(ago((13 * 24 + 23) * HOUR), now)).toBe('13 d ago')
    expect(formatAgeShort(ago(14 * 24 * HOUR), now)).toBe('2 w ago')
    expect(formatAgeShort(ago(55 * 24 * HOUR), now)).toBe('7 w ago')
    expect(formatAgeShort(ago(-HOUR), now)).toBe('under 1 h ago')
    expect(formatAgeShort(null, now)).toBe('n/a')
  })

  it('formats UTC instants', () => {
    expect(formatUtc('2026-11-30T06:15:04Z')).toBe('Nov 30, 06:15 UTC')
    expect(formatUtc('yesterday')).toBe('n/a')
    expect(formatUtcTime('2026-12-08T12:47:42Z')).toBe('12:47 UTC')
    expect(formatUtcDay('2026-12-08T07:17:42Z')).toBe('Dec 8')
    expect(formatUtcDay('2026-12-08T23:59:59-05:00')).toBe('Dec 9')
  })
})
