/**
 * Globe hover readouts. react-globe.gl renders these strings as HTML, so every data
 * value is escaped and every color is validated before it reaches a style attribute.
 */
import type { GlobeArc, GlobePoint, OriginInfo } from '../../types/bundles'
import { NO_DATA_COLOR, WARMING_COLOR } from '../../lib/colors'
import { type ColorMode, type StatusScores, routeColor, warmupText } from '../../lib/deals'
import { escapeHtml as esc, formatInt, formatPriceDelta, formatStops, formatTrip, formatUsd } from '../../lib/format'

const ARROW =
  '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.25" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M5 12h14M13 6l6 6-6 6"/></svg>'

export function safeHex(color: string | null | undefined, fallback = NO_DATA_COLOR): string {
  return color && /^#[0-9A-Fa-f]{6}$/.test(color) ? color : fallback
}

function dealLine(r: StatusScores & { sample_days: number }, mode: ColorMode, requiredDays: number): string {
  if (r.status === 'VERIFIED' && r.drop_pct !== null) {
    const c = safeHex(routeColor(r, mode))
    return `<span class="tt-key" style="background:${c}"></span><span class="tt-mono" style="color:${c};font-weight:700">${esc(formatPriceDelta(r.drop_pct))}</span><span class="tt-sub">vs median</span>`
  }
  if (r.status === 'WARMING_UP') {
    const c = mode === 'preview' ? safeHex(routeColor(r, mode), WARMING_COLOR) : WARMING_COLOR
    const preview =
      mode === 'preview' && r.provisional_value_score !== null
        ? `<span class="tt-sub">value ${esc(String(Math.round(r.provisional_value_score)))}/100</span>`
        : ''
    return `<span class="tt-key" style="background:${c}"></span><span class="tt-mono" style="color:${WARMING_COLOR}">${esc(warmupText(r.sample_days, requiredDays))}</span>${preview}`
  }
  return `<span class="tt-sub">No current fare</span>`
}

export function arcTooltip(a: GlobeArc, cityName: string, nationName: string, mode: ColorMode, requiredDays: number): string {
  const trip = formatTrip(a.depart_date, a.return_date, a.nights) + (a.window === 'flex' ? ' · flex' : '')
  const carrier = [formatStops(a.stops), a.airline].filter(Boolean).join(' · ')
  return (
    `<div class="tt-row"><span class="tt-route">${esc(a.origin)}</span>${ARROW}<span>${esc(cityName)}, ${esc(nationName)}</span></div>` +
    `<div class="tt-row" style="margin-top:4px"><span class="tt-price">${esc(formatUsd(a.price_usd))}</span>${dealLine(a, mode, requiredDays)}</div>` +
    `<div class="tt-sub tt-mono">${esc(trip)}</div>` +
    `<div class="tt-sub">${esc(carrier)}</div>`
  )
}

export function cityTooltip(p: GlobePoint, withFares: number, mode: ColorMode, requiredDays: number): string {
  const head = `<div class="tt-row"><span style="font-weight:700">${esc(p.city_name)}, ${esc(p.nation)}</span><span class="tt-sub tt-mono">${esc(p.city)}</span></div>`
  if (!p.best) {
    return `${head}<div class="tt-sub">No current fares from the six home airports</div>`
  }
  const b = p.best
  return (
    head +
    `<div class="tt-row" style="margin-top:4px"><span class="tt-route">${esc(b.origin)}</span><span class="tt-price">${esc(formatUsd(b.price_usd))}</span>${dealLine(b, mode, requiredDays)}</div>` +
    `<div class="tt-sub tt-mono">${esc(formatTrip(b.depart_date, b.return_date, b.nights))}</div>` +
    `<div class="tt-sub">${esc(`${withFares} of 6 airports with fares`)}</div>`
  )
}

export function hubTooltip(o: OriginInfo, routesWithFares: number, isFiltered: boolean): string {
  return (
    `<div class="tt-row"><span class="tt-route">${esc(o.iata)}</span><span>${esc(o.short_name)}</span></div>` +
    `<div class="tt-sub">${esc(`${formatInt(routesWithFares)} routes with fares`)}</div>` +
    `<div class="tt-sub">${isFiltered ? 'Click to show all airports' : `Click to show only ${esc(o.iata)}`}</div>`
  )
}
