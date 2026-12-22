import { describe, expect, it } from 'vitest'
import type { TripRef } from '../../types/bundles'
import { loadSummary } from '../../test/fixtures'
import { TIER_LABELS } from '../../lib/colors'
import { formatPriceDelta, formatTrip, formatUsd } from '../../lib/format'
import { type TooltipContext, arcTooltip, homeTooltip, pointTooltip } from './tooltips'

const summary = loadSummary()
const HOUR = 3_600_000

/** The text a reader sees: tags removed, one line per block. */
function lines(html: string): string[] {
  const root = document.createElement('div')
  root.innerHTML = html
  return Array.from(root.children).map((el) => (el.textContent ?? '').replace(/\s+/g, ' ').trim())
}

function context(trip: TripRef, hoursLater: number): TooltipContext {
  return {
    mode: 'deal',
    requiredDays: summary.settings.min_baseline_days,
    nowMs: Date.parse(trip.observed_at) + hoursLater * HOUR,
  }
}

describe('globe tooltips', () => {
  it('describes a trip with a deal score in the lines of §10.5', () => {
    const arc: TripRef = { ...summary.globe.arcs.find((a) => a.status === 'VERIFIED')!, origin: 'PHL', stops: 1 }
    expect(lines(arcTooltip(arc, context(arc, 3 * 24 + 5)))).toEqual([
      `${arc.city_name}, ${arc.nation}`,
      `${arc.label} · ${formatUsd(arc.price_usd)}`,
      formatTrip(arc.depart_date, arc.return_date, arc.days),
      `${formatPriceDelta(arc.scores.drop_pct!)} vs usual ${TIER_LABELS[arc.scores.tier!]}`,
      'Checked 3 days ago · from PHL · up to 1 stop',
    ])
  })

  it('shows the warming pill for a trip without a deal score', () => {
    const arc = summary.globe.arcs.find((a) => a.status === 'WARMING_UP')!
    const required = summary.settings.min_baseline_days
    const text = lines(arcTooltip(arc, context(arc, 0.5)))
    expect(text[3]).toBe(`Warming up ${Math.min(arc.sample_days, required)}/${required} days`)
    expect(text[4]).toMatch(/^Checked within the last hour · from [A-Z]{3} · /)
  })

  it.each([
    [0, 'nonstop'],
    [1, 'up to 1 stop'],
    [2, 'up to 2 stops'],
  ])('names the home airport and the larger number of stops, here %i', (stops, text) => {
    const arc: TripRef = { ...summary.globe.arcs[0], origin: 'JFK', stops }
    expect(lines(arcTooltip(arc, context(arc, 48))).at(-1)).toBe(`Checked 2 days ago · from JFK · ${text}`)
  })

  it('describes a city point by the trip it shows, or says why there is none', () => {
    const point = summary.globe.points.find((p) => p.best !== null)!
    const ctx = context(point.best!, 2)
    expect(pointTooltip(point, point.best, null, ctx)).toBe(arcTooltip(point.best!, ctx))
    expect(lines(pointTooltip(point, null, null, ctx))).toEqual([`${point.city_name}, ${point.nation}`, 'No price'])
    expect(lines(pointTooltip(point, null, 'Long weekend', ctx))).toEqual([
      `${point.city_name}, ${point.nation}`,
      'Not looked for. Too far for: Long weekend',
    ])
  })

  it('names the home airports at the home point', () => {
    expect(lines(homeTooltip(summary.origins))).toEqual([
      `Home: the middle of your six home airports (${summary.origins.map((o) => o.iata).join(', ')}). Every price is the cheapest of the six.`,
    ])
  })

  it('escapes the text of the bundle', () => {
    const arc = summary.globe.arcs[0]
    const html = arcTooltip({ ...arc, city_name: '<img src=x>', nation: 'A & B' }, context(arc, 1))
    expect(html).not.toContain('<img')
    expect(lines(html)[0]).toBe('<img src=x>, A & B')
  })
})
