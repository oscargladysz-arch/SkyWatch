/** The calendar of the owner as a year of bars (ARCHITECTURE.md §10.8; pure, tested). Places are percent of the year shown. */
import type { CalendarBlock, CalendarWindow } from '../../types/bundles'
import { formatDates, parseCalendarDate } from '../../lib/format'

export interface YearBar {
  id: string
  start: number
  width: number
}

/** `at` is where the text starts, or where it ends for a label in front of its bar. */
export interface YearLabel {
  text: string
  side: 'inside' | 'after' | 'before'
  at: number
}

export interface YearRow {
  name: 'Long weekends' | 'Breaks' | 'Classes' | 'No trips'
  bars: YearBar[]
  labels: YearLabel[]
}

export interface Year {
  months: Array<{ name: string; at: number }>
  rows: YearRow[]
  /** Every break, term and blackout has a label with its dates. */
  complete: boolean
}

/** The widest a character of a label gets on average, in px. */
const CHAR_PX = 6.3
/** The gap between a bar and its label. */
const GAP = 1

const WEEKDAYS = ['SUN', 'MON', 'TUE', 'WED', 'THU', 'FRI', 'SAT']
const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec']

/** The number of a calendar day; days count in UTC, where each has 24 hours. */
const dayOf = (date: string) => Date.parse(date.slice(0, 10)) / 86_400_000
const dateOf = (day: number) => new Date(day * 86_400_000).toISOString().slice(0, 10)

type Span = YearBar & { name: string; dates: string }

/**
 * The labels of a row: inside a long bar, else behind it, there without the dates when only the name fits, or together
 * with the next bars when they stand too close. The last choice is the place in front of the bar.
 */
function labelsOf(spans: readonly Span[], width: number): { labels: YearLabel[]; complete: boolean } {
  const fits = (text: string, room: number) => width > 0 && (text.length * CHAR_PX * 100) / width <= room
  const full = (s: Span) => `${s.name}, ${s.dates}`
  const end = (s: Span) => s.start + s.width
  const labels: YearLabel[] = []
  let complete = true
  /** Up to here the row is taken by a bar or a label. */
  let taken = 0

  /** The label of the bars from..to behind the last of them, and whether it has the dates. */
  const behind = (from: number, to: number): { text: string; dated: boolean } | null => {
    const group = spans.slice(from, to + 1)
    const room = (spans[to + 1]?.start ?? 100 + GAP) - GAP - end(spans[to]) - GAP
    const dated = group.map(full).join(', and ')
    if (fits(dated, room)) return { text: dated, dated: true }
    const names = group.map((s) => s.name).join(' and ')
    return fits(names, room) ? { text: names, dated: false } : null
  }

  for (let i = 0; i < spans.length; i++) {
    const span = spans[i]
    if (fits(full(span), span.width - 2 * GAP)) {
      labels.push({ text: full(span), side: 'inside', at: span.start + GAP })
      taken = end(span)
      continue
    }
    let last = i
    let label = behind(i, last)
    while (label === null && last + 1 < spans.length) label = behind(i, ++last)
    if (label !== null) {
      const at = end(spans[last]) + GAP
      labels.push({ text: label.text, side: 'after', at })
      complete &&= label.dated
      taken = at + (label.text.length * CHAR_PX * 100) / width
      i = last
      continue
    }
    const before = [full(span), span.name].find((text) => fits(text, span.start - GAP - taken - (taken > 0 ? GAP : 0)))
    if (before !== undefined) labels.push({ text: before, side: 'before', at: span.start - GAP })
    complete &&= before === full(span)
    taken = end(span)
  }
  return { labels, complete }
}

/** `width` is that of the bars in px, 0 while it is not known: then there are no labels. */
export function yearOf(calendar: Pick<CalendarBlock, 'first_depart' | 'last_return' | 'trip_types' | 'slots' | 'breaks' | 'blackouts'> & Partial<Pick<CalendarBlock, 'terms'>>, width: number): Year {
  const first = dayOf(calendar.first_depart)
  const last = dayOf(calendar.last_return)
  const percent = (days: number) => (days * 100) / (last - first + 1)
  const bar = (id: string, from: number, to: number): YearBar => {
    const start = Math.max(from, first)
    return { id, start: percent(start - first), width: percent(Math.min(to, last) - start + 1) }
  }

  let complete = true
  const windowRow = (name: YearRow['name'], windows: readonly CalendarWindow[] = []): YearRow => {
    const spans = windows
      .filter((w) => dayOf(w.last_day) >= first && dayOf(w.first_day) <= last)
      .map((w) => ({ ...bar(w.id, dayOf(w.first_day), dayOf(w.last_day)), name: w.name, dates: formatDates(w.first_day, w.last_day) }))
    const { labels, complete: all } = labelsOf(spans, width)
    complete &&= all
    return { name, bars: spans.map(({ id, start, width: long }) => ({ id, start, width: long })), labels }
  }

  const weekends: YearBar[] = []
  for (const slot of calendar.slots) {
    const type = calendar.trip_types.find((t) => t.trip === slot.trip)
    if (!type || type.depart_weekday === null) continue
    const blocked = (from: number, to: number) => calendar.blackouts.some((w) => dayOf(w.first_day) <= to && dayOf(w.last_day) >= from)
    for (let day = dayOf(slot.first_depart); day + type.days_min - 1 <= dayOf(slot.last_return); day++) {
      const home = day + type.days_min - 1
      const date = dateOf(day)
      if (WEEKDAYS[parseCalendarDate(date)!.weekday] === type.depart_weekday && !blocked(day, home)) weekends.push(bar(date, day, home))
    }
  }

  const months: Year['months'] = []
  for (let day = first; day <= last; day++) {
    const date = parseCalendarDate(dateOf(day))!
    if (date.day === 1) months.push({ name: MONTHS[date.month - 1], at: percent(day - first) })
  }

  const rows: YearRow[] = [
    { name: 'Long weekends', bars: weekends, labels: [] },
    windowRow('Breaks', calendar.breaks),
    windowRow('Classes', calendar.terms),
    windowRow('No trips', calendar.blackouts),
  ]
  return { months, rows: rows.filter((r) => r.bars.length > 0), complete }
}
