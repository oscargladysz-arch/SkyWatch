/**
 * Display formatting (ARCHITECTURE.md §10.2). Dates in bundles are calendar dates ('YYYY-MM-DD'):
 * they are parsed into their components and never pass through the local timezone, so
 * '2027-05-14' renders as 'Fri May 14' everywhere on Earth. Missing values render as 'n/a'.
 */
import { round1 } from './colors'

const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec']
const WEEKDAYS = ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat']
const NUMBER_WORDS = ['one', 'two', 'three', 'four', 'five', 'six', 'seven', 'eight', 'nine', 'ten']

/** Typographic minus (U+2212); B612 and JetBrains Mono both carry the glyph. */
export const MINUS = '−'
/** The text of a missing value. */
export const NOT_AVAILABLE = 'n/a'

/**
 * A count and its noun, by the rule "Counts in texts" of ARCHITECTURE.md: the singular for 1, otherwise the plural,
 * which defaults to the singular plus "s".
 * plural(1, 'trip') is '1 trip', plural(0, 'trip') is '0 trips', plural(3, 'entry', 'entries') is '3 entries'.
 */
export function plural(n: number, singular: string, plural?: string): string {
  return `${n} ${n === 1 ? singular : (plural ?? `${singular}s`)}`
}

/**
 * A count written as a word, like number_word of the alerts: 1 to 10 give 'one' to 'ten', any other count
 * its digits. The noun after it follows plural: 'six home airports', 'one home airport'.
 */
export function numberWord(n: number): string {
  return Number.isInteger(n) && n >= 1 && n <= NUMBER_WORDS.length ? NUMBER_WORDS[n - 1] : String(n)
}

export interface CalendarDate {
  year: number
  month: number // 1..12
  day: number // 1..31
  weekday: number // 0 = Sunday
}

/** Parse 'YYYY-MM-DD' (or the date part of an ISO timestamp) as a calendar date; null for anything else. */
export function parseCalendarDate(value: string | null | undefined): CalendarDate | null {
  if (!value) return null
  const m = /^(\d{4})-(\d{2})-(\d{2})/.exec(value)
  if (!m) return null
  const year = Number(m[1])
  const month = Number(m[2])
  const day = Number(m[3])
  // Date.UTC keeps the arithmetic in UTC, so no local offset can shift the weekday.
  const utc = new Date(Date.UTC(year, month - 1, day))
  if (month < 1 || month > 12 || utc.getUTCDate() !== day) return null
  return { year, month, day, weekday: utc.getUTCDay() }
}

/** 'Thu Jun 3' */
export function formatDay(value: string | null | undefined): string {
  const d = parseCalendarDate(value)
  if (!d) return NOT_AVAILABLE
  return `${WEEKDAYS[d.weekday]} ${MONTHS[d.month - 1]} ${d.day}`
}

/** 'Thu Mar 4, 2027', or 'Mar 4, 2027' without the weekday. */
export function formatCalendarDay(value: string | null | undefined, withWeekday = true): string {
  const d = parseCalendarDate(value)
  if (!d) return NOT_AVAILABLE
  const date = `${MONTHS[d.month - 1]} ${d.day}, ${d.year}`
  return withWeekday ? `${WEEKDAYS[d.weekday]} ${date}` : date
}

/** 'Thu Jun 3 → Sun Jun 6' */
export function formatDateRange(depart: string, ret: string): string {
  return `${formatDay(depart)} → ${formatDay(ret)}`
}

/** 'Thu Jun 3 → Sun Jun 6 · 4 days' (days count both travel days). */
export function formatTrip(depart: string, ret: string, days: number): string {
  return `${formatDateRange(depart, ret)} · ${plural(days, 'day')}`
}

/**
 * The clock of a local time: '2027-06-03T23:10' is '11:10 PM'. Take-offs and landings are local to their airport and
 * name no time zone, so the text is read as it stands.
 */
export function formatClock(local: string): string {
  const m = /^\d{4}-\d{2}-\d{2}T([01]\d|2[0-3]):([0-5]\d)/.exec(local)
  if (!m) return NOT_AVAILABLE
  const hour = Number(m[1])
  return `${hour % 12 || 12}:${m[2]} ${hour < 12 ? 'AM' : 'PM'}`
}

/** What follows the clock of a landing on another date than the take-off: ' +1', ' +2' or, across the date line, ' −1'. */
export function formatDayOffset(departs: string, arrives: string): string {
  // Dates without a time count as UTC, where every day has 24 hours.
  const days = (Date.parse(arrives.slice(0, 10)) - Date.parse(departs.slice(0, 10))) / 86_400_000
  if (!days) return ''
  return ` ${days < 0 ? MINUS : '+'}${Math.abs(days)}`
}

const usd = new Intl.NumberFormat('en-US', { style: 'currency', currency: 'USD', maximumFractionDigits: 0 })
const int = new Intl.NumberFormat('en-US', { maximumFractionDigits: 0 })

function isFiniteNumber(value: number | null | undefined): value is number {
  return typeof value === 'number' && Number.isFinite(value)
}

/** '$1,234' */
export function formatUsd(value: number | null | undefined): string {
  if (!isFiniteNumber(value)) return NOT_AVAILABLE
  return usd.format(Math.round(value))
}

/** '1,986' */
export function formatInt(value: number | null | undefined): string {
  if (!isFiniteNumber(value)) return NOT_AVAILABLE
  return int.format(Math.round(value))
}

/** '4,199 km' (whole km). */
export function formatKm(value: number | null | undefined): string {
  if (!isFiniteNumber(value)) return NOT_AVAILABLE
  return `${formatInt(value)} km`
}

/** '98.7%' (one decimal unless whole). */
export function formatPct(value: number | null | undefined, digits = 1): string {
  if (!isFiniteNumber(value)) return NOT_AVAILABLE
  const fixed = value.toFixed(digits)
  return `${fixed.endsWith('.0') ? fixed.slice(0, -2) : fixed}%`
}

/** Round half away from zero (so -4.5 -> -5, matching how people read percentages). */
export function roundAway(value: number): number {
  return Math.sign(value) * Math.round(Math.abs(value))
}

/**
 * Price against the usual price, as the deal pill shows it: drop_pct 26.2 (cheaper) gives '−26%',
 * drop_pct -12 (pricier) gives '+12%'. Whole percent; zero gives '0%'.
 */
export function formatPriceDelta(dropPct: number): string {
  const delta = roundAway(-dropPct)
  if (delta === 0) return '0%'
  return delta < 0 ? `${MINUS}${Math.abs(delta)}%` : `+${delta}%`
}

/**
 * The deal pill's tooltip (§10.2), one decimal: '26.2% below the usual price of $458', '12.0% above the
 * usual price of $458', 'At the usual price of $458'. Without the usual price the amount is left out.
 */
export function formatPriceDeltaPrecise(dropPct: number, usualPrice: number | null = null): string {
  const of = isFiniteNumber(usualPrice) ? ` of ${formatUsd(usualPrice)}` : ''
  if (dropPct === 0) return `At the usual price${of}`
  return `${Math.abs(dropPct).toFixed(1)}% ${dropPct > 0 ? 'below' : 'above'} the usual price${of}`
}

/** Travel time: 360 gives '6 h', 405 '6 h 45 min', 45 '45 min'. */
export function formatMinutes(minutes: number | null | undefined): string {
  if (!isFiniteNumber(minutes)) return NOT_AVAILABLE
  const total = Math.max(0, Math.round(minutes))
  const h = Math.floor(total / 60)
  const m = total % 60
  if (h === 0) return `${m} min`
  return m === 0 ? `${h} h` : `${h} h ${m} min`
}

/** A time limit of the settings: 168 hours are '7 days', 36 hours, which are no whole days, '36 hours'. */
export function formatDuration(hours: number): string {
  return hours % 24 === 0 ? plural(hours / 24, 'day') : plural(hours, 'hour')
}

/** Median age of prices (§10.9): hours under 48 ('0 h', '5.5 h'), otherwise days with one decimal ('12.3 days'). */
export function formatHours(hours: number | null | undefined): string {
  if (!isFiniteNumber(hours)) return NOT_AVAILABLE
  if (hours < 48) return `${round1(hours)} h`
  return `${round1(hours / 24).toFixed(1)} days`
}

/** '412 ms', '8.2 s' */
export function formatLatency(ms: number | null | undefined): string {
  if (!isFiniteNumber(ms)) return NOT_AVAILABLE
  const rounded = Math.round(ms)
  return rounded >= 1000 ? `${(ms / 1000).toFixed(1)} s` : `${rounded} ms`
}

function parseInstant(iso: string | null | undefined): number | null {
  if (!iso) return null
  const t = Date.parse(iso)
  return Number.isNaN(t) ? null : t
}

/** Human span: '2h 14m', '3d 4h', '45s'. */
function formatSpan(ms: number): string {
  const s = Math.max(0, Math.round(ms / 1000))
  if (s < 60) return `${s}s`
  const m = Math.floor(s / 60)
  if (m < 60) return `${m}m`
  const h = Math.floor(m / 60)
  if (h < 48) return `${h}h ${String(m % 60).padStart(2, '0')}m`
  const d = Math.floor(h / 24)
  return `${d}d ${h % 24}h`
}

/** Relative time of a run from an ISO timestamp: '2h 14m ago', 'in 5m', 'just now'. */
export function formatRelative(iso: string | null | undefined, nowMs: number): string {
  const t = parseInstant(iso)
  if (t === null) return NOT_AVAILABLE
  const diff = nowMs - t
  if (Math.abs(diff) < 45_000) return 'just now'
  return diff >= 0 ? `${formatSpan(diff)} ago` : `in ${formatSpan(-diff)}`
}

/**
 * Age of a price (§10.2), from observed_at or checked_at to now, floored: 'within the last hour',
 * '5 hours ago' under a day, '2 days ago' under 14 days, otherwise '3 weeks ago'.
 */
export function formatAge(iso: string | null | undefined, nowMs: number): string {
  const t = parseInstant(iso)
  if (t === null) return NOT_AVAILABLE
  const hours = Math.floor((nowMs - t) / 3_600_000)
  if (hours < 1) return 'within the last hour'
  if (hours < 24) return `${plural(hours, 'hour')} ago`
  const days = Math.floor(hours / 24)
  if (days < 14) return `${plural(days, 'day')} ago`
  return `${plural(Math.floor(days / 7), 'week')} ago`
}

/** The age of a price where space is short: '<1h ago', '5h ago', '3d ago', '3w ago', in the steps of formatAge. */
export function formatAgeShort(iso: string | null | undefined, nowMs: number): string {
  const t = parseInstant(iso)
  if (t === null) return NOT_AVAILABLE
  const hours = Math.floor((nowMs - t) / 3_600_000)
  if (hours < 1) return '<1h ago'
  if (hours < 24) return `${hours}h ago`
  const days = Math.floor(hours / 24)
  return days < 14 ? `${days}d ago` : `${Math.floor(days / 7)}w ago`
}

function utcClock(d: Date, withSeconds: boolean): string {
  const hh = String(d.getUTCHours()).padStart(2, '0')
  const mm = String(d.getUTCMinutes()).padStart(2, '0')
  const ss = String(d.getUTCSeconds()).padStart(2, '0')
  return `${hh}:${mm}${withSeconds ? `:${ss}` : ''}`
}

/** 'Dec 8 07:17 UTC' (timestamps are UTC instants; shown in UTC to match the cron). */
export function formatUtc(iso: string | null | undefined, withSeconds = false): string {
  const t = parseInstant(iso)
  if (t === null) return NOT_AVAILABLE
  const d = new Date(t)
  return `${MONTHS[d.getUTCMonth()]} ${d.getUTCDate()} ${utcClock(d, withSeconds)} UTC`
}

/** '12:47 UTC' */
export function formatUtcTime(iso: string | null | undefined): string {
  const t = parseInstant(iso)
  if (t === null) return NOT_AVAILABLE
  return `${utcClock(new Date(t), false)} UTC`
}

/** Short UTC label for chart axes: 'Dec 8 07Z'. */
export function formatUtcShort(iso: string): string {
  const t = parseInstant(iso)
  if (t === null) return ''
  const d = new Date(t)
  return `${MONTHS[d.getUTCMonth()]} ${d.getUTCDate()} ${String(d.getUTCHours()).padStart(2, '0')}Z`
}

/** Escape text for the globe's HTML tooltips (data is untrusted). */
export function escapeHtml(value: string): string {
  return value
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;')
}
