/**
 * Globe hover readouts (ARCHITECTURE.md §10.5). react-globe.gl renders these strings as HTML, so
 * every data value is escaped and every color is validated before it reaches a style attribute.
 */
import type { GlobePoint, TripRef } from '../../types/bundles'
import { NO_DATA_COLOR, TIER_LABELS, WARMING_COLOR } from '../../lib/colors'
import { type ColorMode, tripColor, warmupText } from '../../lib/deals'
import { escapeHtml as esc, formatAge, formatPriceDelta, formatTrip, formatUsd, numberWord } from '../../lib/format'
import { homeAirportsText, maxStopsText } from '../../lib/tripText'

export interface TooltipContext {
  mode: ColorMode
  /** history.min_baseline_days, for "Warming up 2/7 days". */
  requiredDays: number
  nowMs: number
}

function safeHex(color: string | null | undefined, fallback = NO_DATA_COLOR): string {
  return color && /^#[0-9A-Fa-f]{6}$/.test(color) ? color : fallback
}

function heading(city: string, nation: string): string {
  return `<div class="tt-row"><span style="font-weight:700">${esc(city)}, ${esc(nation)}</span></div>`
}

/** The deal pill and the tier label, or the warming pill; the swatch has the color the globe draws. */
function verdictLine(t: TripRef, ctx: TooltipContext): string {
  const swatch = `<span class="tt-key" style="background:${safeHex(tripColor(t, ctx.mode))}"></span>`
  const { drop_pct: drop, tier } = t.scores
  if (t.status === 'VERIFIED' && drop !== null && tier !== null) {
    const c = safeHex(t.scores.color)
    return (
      `<div class="tt-row">${swatch} <span class="tt-mono" style="color:${c};font-weight:700">${esc(`${formatPriceDelta(drop)} vs usual`)}</span> ` +
      `<span class="tt-sub">${esc(TIER_LABELS[tier])}</span></div>`
    )
  }
  return `<div class="tt-row">${swatch} <span class="tt-mono" style="color:${WARMING_COLOR}">${esc(warmupText(t.sample_days, ctx.requiredDays))}</span></div>`
}

function tripLines(t: TripRef, ctx: TooltipContext): string {
  return (
    heading(t.city_name, t.nation) +
    `<div class="tt-row" style="margin-top:4px"><span class="tt-trip">${esc(t.label)}</span> <span class="tt-sub">·</span> <span class="tt-price">${esc(formatUsd(t.price_usd))}</span></div>` +
    `<div class="tt-sub tt-mono">${esc(formatTrip(t.depart_date, t.return_date, t.days))}</div>` +
    verdictLine(t, ctx) +
    `<div class="tt-sub">${esc(`Checked ${formatAge(t.observed_at, ctx.nowMs)}`)} · <span style="white-space:nowrap">${esc(`from ${t.origin} · ${maxStopsText(t.stops)}`)}</span></div>`
  )
}

/** "{City}, {Nation}" / "{label} · $price" / dates / deal or warming pill / "Checked … · from JFK · nonstop". */
export function arcTooltip(arc: TripRef, ctx: TooltipContext): string {
  return tripLines(arc, ctx)
}

/**
 * A city point: the lines of the trip it shows; "No price" without one; and, when the trip filter
 * names a type the city is too far for, "Not looked for. Too far for: {label}".
 */
export function pointTooltip(point: GlobePoint, shown: TripRef | null, tooFarFor: string | null, ctx: TooltipContext): string {
  if (tooFarFor !== null) return `${heading(point.city_name, point.nation)}<div class="tt-sub">${esc(`Not looked for. Too far for: ${tooFarFor}`)}</div>`
  if (shown) return tripLines(shown, ctx)
  return `${heading(point.city_name, point.nation)}<div class="tt-sub">No price</div>`
}

/** "Home: the middle of your six home airports (EWR, …). Every price is the cheapest of the six." */
export function homeTooltip(origins: readonly { iata: string }[]): string {
  const codes = origins.map((o) => o.iata).join(', ')
  const text = `the middle of your ${homeAirportsText(origins.length)} (${codes}). Every price is the cheapest of the ${numberWord(origins.length)}.`
  return `<div><span style="font-weight:700">Home:</span> <span class="tt-sub">${esc(text)}</span></div>`
}
