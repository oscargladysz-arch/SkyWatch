import { describe, expect, it } from 'vitest'
import type { CalendarBlock, CalendarWindow } from '../../types/bundles'
import { loadSummary } from '../../test/fixtures'
import { yearOf } from './year'

const { calendar } = loadSummary()
const window = (name: string, first_day: string, last_day: string): CalendarWindow => ({ id: name, name, first_day, last_day, days: 1 })
/** The width of the year on a page of 1440 px. */
const WIDE = 1194
const year = (change: Partial<CalendarBlock> = {}, width = WIDE) => yearOf({ ...calendar, ...change }, width)
const row = (name: string, change: Partial<CalendarBlock> = {}, width = WIDE) => {
  const found = year(change, width).rows.find((r) => r.name === name)
  if (!found) throw new Error(`the year has no row ${name}`)
  return found
}
/** The axis of these calendars has 100 days, so a day is one percent. */
const hundredDays = { first_depart: '2027-01-01', last_return: '2027-04-10' }

describe('the year of the calendar', () => {
  it('has a bar for every long weekend SkyWatch can look for, none on a day without trips', () => {
    const slot = calendar.slots.find((s) => s.trip === 'long_weekend')
    expect(row('Long weekends').bars).toHaveLength(slot?.options ?? 0)
  })

  it('has no long weekend after the last one of its slot', () => {
    const slots = calendar.slots.map((s) => (s.trip === 'long_weekend' ? { ...s, last_return: '2027-07-11' } : s))
    const ids = row('Long weekends', { slots }).bars.map((b) => b.id)
    expect(ids.at(-1)).toBe('2027-07-08')
    expect(ids).toEqual(row('Long weekends').bars.map((b) => b.id).filter((id) => id <= '2027-07-08'))
  })

  it('has rows for long weekends, breaks, classes and days without trips, and leaves out an empty one', () => {
    expect(year().rows.map((r) => r.name)).toEqual(['Long weekends', 'Breaks', 'Classes', 'No trips'])
    const slots = calendar.slots.filter((s) => s.trip !== 'long_weekend')
    expect(year({ slots, terms: [], breaks: [] }).rows.map((r) => r.name)).toEqual(['No trips'])
  })

  it('reads the calendar of the version before, which knows no terms', () => {
    const { terms: _terms, ...older } = calendar
    expect(yearOf(older as CalendarBlock, WIDE).rows.map((r) => r.name)).toEqual(['Long weekends', 'Breaks', 'No trips'])
  })

  it('marks the first of each month', () => {
    expect(year(hundredDays).months).toEqual([
      { name: 'Jan', at: 0 },
      { name: 'Feb', at: 31 },
      { name: 'Mar', at: 59 },
      { name: 'Apr', at: 90 },
    ])
  })

  it('cuts a window at the ends of the year and leaves out one that is over', () => {
    const breaks = [window('Over', '2026-11-01', '2026-12-31'), window('Now', '2026-12-20', '2027-01-10'), window('Later', '2027-04-01', '2027-05-10')]
    expect(row('Breaks', { ...hundredDays, breaks }).bars).toEqual([
      { id: 'Now', start: 0, width: 10 },
      { id: 'Later', start: 90, width: 10 },
    ])
  })

  const live = { first_depart: '2026-12-24', last_return: '2027-12-23' }
  const labels = (name: string, width: number, change: Partial<CalendarBlock> = live) => row(name, change, width).labels.map(({ text, side }) => [side, text])

  it('writes the label into a long bar, else behind it, and names neighbours together', () => {
    expect(labels('Long weekends', WIDE)).toEqual([])
    expect(labels('Breaks', WIDE)).toEqual([['after', 'Spring break, Mar 4 to 14'], ['after', 'After graduation, May 17 to Jul 16']])
    expect(labels('Classes', WIDE)).toEqual([['inside', 'Spring classes, Jan 11 to Apr 28']])
    expect(labels('No trips', WIDE)).toEqual([['after', 'Spring finals, May 1 to 7, and Commencement weekend, May 13 to 16']])
    expect(year(live).complete).toBe(true)
  })

  it('leaves the dates out where only the name fits, and says that the labels are not complete', () => {
    expect(labels('Breaks', 778)).toEqual([['after', 'Spring break'], ['after', 'After graduation, May 17 to Jul 16']])
    expect(year(live, 778).complete).toBe(false)
  })

  it('writes no label before the width is known', () => {
    expect(year(live, 0).rows.flatMap((r) => r.labels)).toEqual([])
    expect(year(live, 0).complete).toBe(false)
  })

  it('writes the label in front of a bar at the end of the year', () => {
    const breaks = [window('Late break', '2027-04-01', '2027-04-08')]
    expect(row('Breaks', { ...hundredDays, breaks }, 800).labels).toEqual([{ text: 'Late break, Apr 1 to 8', side: 'before', at: 89 }])
  })

  it('never writes a label over a bar or another label', () => {
    const breaks = [
      window('A break with quite a long name', '2027-01-05', '2027-01-08'),
      window('Another break with a long name', '2027-02-20', '2027-02-25'),
      window('The last break of this calendar', '2027-04-01', '2027-04-08'),
    ]
    for (let width = 300; width <= 1500; width += 50) {
      const { bars, labels: texts } = row('Breaks', { ...hundredDays, breaks }, width)
      const spans = texts.map(({ text, side, at }) => {
        const long = (text.length * 6.3 * 100) / width
        return side === 'before' ? [at - long, at] : [at, at + long]
      })
      const all = [...spans, ...bars.map(({ start, width: long }) => [start, start + long])].sort((a, b) => a[0] - b[0])
      expect(all[0][0]).toBeGreaterThanOrEqual(0)
      expect(all.at(-1)?.[1]).toBeLessThanOrEqual(100)
      for (let i = 1; i < all.length; i++) expect(all[i][0]).toBeGreaterThanOrEqual(all[i - 1][1])
    }
  })
})
