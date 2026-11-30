/**
 * Display formatting. Dates in bundles are calendar dates ('YYYY-MM-DD'): they are
 * parsed into their components and never pass through the local timezone, so
 * '2027-05-14' renders as 'Fri May 14' everywhere on Earth.
 */

const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec']
const WEEKDAYS = ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat']

/** Typographic minus (U+2212); B612 and JetBrains Mono both carry the glyph. */
export const MINUS = '−'
export const EM_DASH = '—'

export interface CalendarDate {
  year: number
  month: number // 1..12
  day: number // 1..31
  weekday: number // 0 = Sunday
}

/** Parse 'YYYY-MM-DD' (or the date part of an ISO timestamp) as a calendar date. */
export function parseCalendarDate(value: string | null | undefined): CalendarDate | null {
  if (!value) return null
  const m = /^(\d{4})-(\d{2})-(\d{2})/.exec(value)
  if (!m) return null
  const year = Number(m[1])
  const month = Number(m[2])
  const day = Number(m[3])
  if (month < 1 || month > 12 || day < 1 || day > 31) return null
  // Date.UTC keeps the arithmetic in UTC, so no local offset can shift the weekday.
  const weekday = new Date(Date.UTC(year, month - 1, day)).getUTCDay()
  return { year, month, day, weekday }
}

/** 'Thu May 14' */
export function formatDay(value: string | null | undefined): string {
  const d = parseCalendarDate(value)
  if (!d) return EM_DASH
  return `${WEEKDAYS[d.weekday]} ${MONTHS[d.month - 1]} ${d.day}`
}

/** 'May 14, 2027' (used in titles / accessible labels where the year matters). */
export function formatDayLong(value: string | null | undefined): string {
  const d = parseCalendarDate(value)
  if (!d) return EM_DASH
  return `${WEEKDAYS[d.weekday]} ${MONTHS[d.month - 1]} ${d.day}, ${d.year}`
}

/** 'Thu May 14 – Mon May 18' */
export function formatDateRange(depart: string, ret: string): string {
  return `${formatDay(depart)} – ${formatDay(ret)}`
}

/** 'Thu May 14 – Mon May 18 · 4n' */
export function formatTrip(depart: string, ret: string, nights: number): string {
  return `${formatDateRange(depart, ret)} · ${nights}n`
}

const usd = new Intl.NumberFormat('en-US', { style: 'currency', currency: 'USD', maximumFractionDigits: 0 })
const int = new Intl.NumberFormat('en-US', { maximumFractionDigits: 0 })

/** '$1,234' or '—' */
export function formatUsd(value: number | null | undefined): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return EM_DASH
  return usd.format(Math.round(value))
}

/** '1,986' */
export function formatInt(value: number | null | undefined): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return EM_DASH
  return int.format(Math.round(value))
}

/** '98.7%' (one decimal unless whole). */
export function formatPct(value: number | null | undefined, digits = 1): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return EM_DASH
  const fixed = value.toFixed(digits)
  return `${fixed.endsWith('.0') ? fixed.slice(0, -2) : fixed}%`
}

/** Round half away from zero (so -4.5 -> -5, matching how people read percentages). */
export function roundAway(value: number): number {
  return Math.sign(value) * Math.round(Math.abs(value))
}

/**
 * Price change versus the prior median, as displayed: drop_pct +27 (cheaper) -> '−27%',
 * drop_pct -14 (pricier) -> '+14%'. Whole percent; zero renders as '0%'.
 */
export function formatPriceDelta(dropPct: number): string {
  const delta = roundAway(-dropPct)
  if (delta === 0) return '0%'
  return delta < 0 ? `${MINUS}${Math.abs(delta)}%` : `+${delta}%`
}

/** Same as formatPriceDelta but keeps one decimal (accessible labels, tooltips). */
export function formatPriceDeltaPrecise(dropPct: number): string {
  const delta = -dropPct
  if (delta === 0) return '0.0%'
  const abs = Math.abs(delta).toFixed(1)
  return delta < 0 ? `${MINUS}${abs}%` : `+${abs}%`
}

/** '412 ms' / '1.24 s' */
export function formatLatency(ms: number | null | undefined): string {
  if (ms === null || ms === undefined || !Number.isFinite(ms)) return EM_DASH
  if (ms >= 10_000) return `${(ms / 1000).toFixed(1)} s`
  if (ms >= 1000) return `${(ms / 1000).toFixed(2)} s`
  return `${Math.round(ms)} ms`
}

/** '3m 41s' / '42s' / '1h 02m' */
export function formatDuration(seconds: number | null | undefined): string {
  if (seconds === null || seconds === undefined || !Number.isFinite(seconds)) return EM_DASH
  const s = Math.max(0, Math.round(seconds))
  const h = Math.floor(s / 3600)
  const m = Math.floor((s % 3600) / 60)
  const rem = s % 60
  if (h > 0) return `${h}h ${String(m).padStart(2, '0')}m`
  if (m > 0) return `${m}m ${String(rem).padStart(2, '0')}s`
  return `${rem}s`
}

/** Countdown 'HH:MM:SS' (clamped at zero). */
export function formatCountdown(ms: number): string {
  const total = Math.max(0, Math.floor(ms / 1000))
  const h = Math.floor(total / 3600)
  const m = Math.floor((total % 3600) / 60)
  const s = total % 60
  return [h, m, s].map((n) => String(n).padStart(2, '0')).join(':')
}

/** Human span: '2h 14m', '3d 4h', '45s'. */
export function formatSpan(ms: number): string {
  const s = Math.max(0, Math.round(ms / 1000))
  if (s < 60) return `${s}s`
  const m = Math.floor(s / 60)
  if (m < 60) return `${m}m`
  const h = Math.floor(m / 60)
  if (h < 48) return `${h}h ${String(m % 60).padStart(2, '0')}m`
  const d = Math.floor(h / 24)
  return `${d}d ${h % 24}h`
}

/** Relative time from an ISO timestamp: '2h 14m ago', 'in 5m', 'just now'. */
export function formatRelative(iso: string | null | undefined, nowMs: number): string {
  if (!iso) return EM_DASH
  const t = Date.parse(iso)
  if (Number.isNaN(t)) return EM_DASH
  const diff = nowMs - t
  if (Math.abs(diff) < 45_000) return 'just now'
  return diff >= 0 ? `${formatSpan(diff)} ago` : `in ${formatSpan(-diff)}`
}

/** 'Nov 29 18:02 UTC' (timestamps are UTC instants; shown in UTC to match the cron). */
export function formatUtc(iso: string | null | undefined, withSeconds = false): string {
  if (!iso) return EM_DASH
  const t = Date.parse(iso)
  if (Number.isNaN(t)) return EM_DASH
  const d = new Date(t)
  const hh = String(d.getUTCHours()).padStart(2, '0')
  const mm = String(d.getUTCMinutes()).padStart(2, '0')
  const ss = String(d.getUTCSeconds()).padStart(2, '0')
  return `${MONTHS[d.getUTCMonth()]} ${d.getUTCDate()} ${hh}:${mm}${withSeconds ? `:${ss}` : ''} UTC`
}

/** Short UTC label for chart axes: '29 18Z'. */
export function formatUtcShort(iso: string): string {
  const t = Date.parse(iso)
  if (Number.isNaN(t)) return ''
  const d = new Date(t)
  return `${MONTHS[d.getUTCMonth()]} ${d.getUTCDate()} ${String(d.getUTCHours()).padStart(2, '0')}Z`
}

/** '1 stop' / 'Nonstop' / '2 stops' / '—' */
export function formatStops(stops: number | null | undefined): string {
  if (stops === null || stops === undefined) return EM_DASH
  if (stops === 0) return 'Nonstop'
  return `${stops} stop${stops === 1 ? '' : 's'}`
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
