import { describe, expect, it } from 'vitest'
import type { LookupStats, Schedule, StopReason, SummaryBundle, TelemetryDoc } from '../types/bundles'
import { loadSummary, loadTelemetry } from '../test/fixtures'
import { DataError } from './data'
import { type StatusText, statusLine } from './statusLine'

const summary = loadSummary()
const demo = loadTelemetry()
const NOW = Date.parse('2026-12-23T19:05:00Z')
const HOUR = 3_600_000
const iso = (ms: number) => new Date(ms).toISOString().replace('.000Z', 'Z')
const LAST = '2026-12-23T18:19:00Z'
const DUE = '2026-12-23T23:49:00Z'

function live(schedule: Partial<Schedule> = {}, patch: Partial<TelemetryDoc> = {}): TelemetryDoc {
  return {
    ...demo, mode: 'live', schedule: { ...demo.schedule, last_run_at: LAST, last_counting_run_at: LAST, due_from: DUE, ...schedule }, ...patch,
  }
}

/** The summary with these counts and with prices of these ages in hours. */
function bundle(stats: Partial<SummaryBundle['stats']> = {}, ages: number[] = [1, 23.9, 24, 50]): SummaryBundle {
  const arcs = ages.map((h, i) => ({ ...summary.globe.arcs[i], observed_at: iso(NOW - h * HOUR) }))
  return {
    ...summary,
    globe: { ...summary.globe, arcs },
    stats: { ...summary.stats, trips_with_fares: 267, trips_total: 363, trips_verified: 142, baseline_maturity_pct: 53.2, ...stats },
  }
}

const wide = (t: StatusText | null | undefined) => (t ? `${t.text}${t.wide ?? ''}.` : null)
const short = (t: StatusText | null | undefined) => (t ? `${t.text}.` : null)

describe('the status line of a live run', () => {
  it('says how the newest run went, when it was and when the next one is due', () => {
    const line = statusLine(bundle(), live(), null, NOW)
    expect(line.icon).toBe('HEALTHY')
    expect(line.word).toBe('Healthy')
    expect(wide(line.health[0])).toBe('Last scrape 46 min ago, at 18:19 UTC.')
    expect(wide(line.health[1])).toBe("The next is due from 23:49 UTC, at GitHub's next hourly trigger.")
    expect(short(line.health[1])).toBe('The next is due from 23:49 UTC.')
  })

  it('says that the next scrape is due once its time has come', () => {
    expect(short(statusLine(bundle(), live({ due_from: LAST }), null, NOW).health[1])).toBe('The next is due now.')
    expect(statusLine(bundle(), live({ due_from: null }), null, NOW).short).toContain('next due now')
  })

  it('counts the searches, the prices, the prices of the last 24 hours and the deal scores', () => {
    const line = statusLine(bundle(), live(), null, NOW)
    expect(line.searches?.map(wide)).toEqual([
      '148 of 250 searches on Kiwi.com found a price.',
      '130 trips checked, then the search limit was reached.',
    ])
    expect(line.searches?.map(short)[1]).toBe('130 trips checked.')
    expect(line.prices.map(wide)).toEqual(['267 of 363 trips have a price, 2 checked in 24 hours.', '142 of them have a deal score (53.2%).'])
    expect(line.prices.map(short)).toEqual(['267 of 363 trips have a price.', '142 of them have a deal score.'])
  })

  it('is one paragraph on a phone', () => {
    expect(statusLine(bundle(), live(), null, NOW).short).toBe(
      'Last scrape 46 min ago, next due from 23:49 UTC. 267 of 363 trips have a price, 142 a deal score.',
    )
  })
})

describe('the status line of a run that went wrong', () => {
  const reasons = ['kiwi blocked the run: http_block after 64 requests', '26 of 61 searches failed']

  it('gives the reason in place of the next scrape, and says that there are more', () => {
    const line = statusLine(bundle(), live({}, { health: { status: 'DEGRADED', reasons } }), null, NOW)
    expect(line.icon).toBe('DEGRADED')
    expect(line.word).toBe('Degraded')
    expect(wide(line.health[1])).toBe('Kiwi.com blocked the run after 64 requests (HTTP block), and 1 more reason.')
    const one = statusLine(bundle(), live({}, { health: { status: 'ERROR', reasons: ["internal error: KeyError: 'REK'"] } }), null, NOW)
    expect(one.word).toBe('Error')
    expect(wide(one.health[1])).toBe("Internal error: KeyError: 'REK'.")
    expect(one.short).toContain("Internal error: KeyError: 'REK'.")
  })

  it('is stale when no scrape that counts has started within three times the planned hours', () => {
    const old = { last_run_at: iso(NOW - 19 * HOUR), last_counting_run_at: iso(NOW - 19 * HOUR) }
    const line = statusLine(bundle(), live(old), null, NOW)
    expect(line.icon).toBe('DEGRADED')
    expect(line.word).toBe('Stale')
    expect(wide(line.health[0])).toBe('Last scrape 19 h ago, at 00:05 UTC.')
    expect(wide(line.health[1])).toBe('No scrape that counts has started in the last 18 hours. Prices may be older than usual.')
    const both = statusLine(bundle(), live(old, { health: { status: 'ERROR', reasons } }), null, NOW)
    expect([both.icon, both.word]).toEqual(['ERROR', 'Error, stale'])
  })

  it.each<[StopReason | null, number, string]>([
    ['all_checked', 363, '363 trips checked, none left to check.'],
    ['time_budget', 90, '90 trips checked, then the time limit was reached.'],
    ['error_streak', 0, 'No trip checked, then too many errors in a row stopped the run.'],
    ['http_block', 31, '31 trips checked, then the source blocked the run.'],
    ['redirect', 1, '1 trip checked, then the source redirected the run.'],
    ['bot_check', 2, '2 trips checked, then the source asked for a bot check.'],
    ['disabled', 0, 'No trip checked, searches are switched off.'],
    [null, 7, '7 trips checked, and the searches did not finish.'],
  ])('says why the searches stopped: %s', (stop_reason, trips_checked, text) => {
    const lookups: LookupStats = { ...demo.lookups, stop_reason, trips_checked }
    expect(wide(statusLine(bundle(), live({}, { lookups }), null, NOW).searches?.[1])).toBe(text)
  })

  it('says when no search found a price or none ran', () => {
    const first = (attempted: number, found: number) =>
      wide(statusLine(bundle(), live({}, { lookups: { ...demo.lookups, attempted, found } }), null, NOW).searches?.[0])
    expect(first(5, 0)).toBe('None of 5 searches on Kiwi.com found a price.')
    expect(first(1, 1)).toBe('1 of 1 search on Kiwi.com found a price.')
    expect(first(0, 0)).toBe('The newest run made no search.')
  })
})

describe('the status line without everything', () => {
  it('has no next scrape in demo and mock data, which never go stale', () => {
    const demoLine = statusLine(bundle(), demo, null, NOW)
    expect(demoLine.word).toBe('Healthy')
    expect(wide(demoLine.health[1])).toBe('Demo data has no next scrape.')
    expect(demoLine.short).not.toContain('next')
    expect(wide(statusLine(bundle(), { ...demo, mode: 'mock' }, null, NOW).health[1])).toBe('Mock data has no next scrape.')
  })

  it('keeps the prices while telemetry loads', () => {
    const line = statusLine(bundle(), null, null, NOW)
    expect([line.icon, line.word]).toEqual([null, 'Loading the newest run…'])
    expect(line.health).toEqual([])
    expect(line.searches).toBeNull()
    expect(short(line.prices[0])).toBe('267 of 363 trips have a price.')
  })

  it('says that the health data is unavailable or being upgraded', () => {
    const http = statusLine(bundle(), null, new DataError('telemetry.json', 'http', 500, 'HTTP 500'), NOW)
    expect([http.icon, http.word, wide(http.health[0])]).toEqual([null, 'Health data unavailable', 'The prices on this page did load.'])
    expect(http.searches).toBeNull()
    const upgrade = statusLine(bundle(), null, new DataError('telemetry.json', 'upgrade', null, 'old'), NOW)
    expect([upgrade.word, wide(upgrade.health[0])]).toEqual(['Health data is being upgraded', 'The next scrape writes it in the new format.'])
  })

  it('says it when no trip has a price or a deal score yet', () => {
    const none = statusLine(bundle({ trips_with_fares: 0, trips_verified: 0 }, []), live(), null, NOW)
    expect(none.prices.map(wide)).toEqual(['None of 363 trips has a price yet.'])
    expect(none.short).toContain('None of 363 trips has a price yet.')
    const warming = statusLine(bundle({ trips_verified: 0 }), live(), null, NOW)
    expect(wide(warming.prices[1])).toBe('None of them has a deal score yet.')
    expect(wide(statusLine(bundle({ trips_verified: 1 }), live(), null, NOW).prices[1])).toBe('1 of them has a deal score (53.2%).')
  })
})
