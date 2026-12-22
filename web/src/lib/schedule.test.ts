import { describe, expect, it } from 'vitest'
import type { LookupStats, Schedule } from '../types/bundles'
import { loadTelemetry } from '../test/fixtures'
import {
  isStale,
  nextScrape,
  nextScrapeSentence,
  nextScrapeShort,
  parseCron,
  scrapeMinutes,
  scrapesPerRound,
  staleTitle,
} from './schedule'

const NOW = Date.parse('2026-12-08T09:31:42Z')
const HOUR = 3_600_000
const iso = (ms: number) => new Date(ms).toISOString().replace('.000Z', 'Z')

const schedule = (partial: Partial<Schedule>): Schedule => ({
  cron: '17 * * * *', cadence_hours: 6, tolerance_minutes: 30, last_run_at: iso(NOW - 2 * HOUR),
  last_counting_run_at: iso(NOW - 2 * HOUR), due_from: iso(NOW + 3.5 * HOUR), ...partial,
})

describe('parseCron', () => {
  it('reads the hourly cron of the scrape workflow', () => {
    expect(parseCron('17 * * * *')).toEqual({ minute: 17, everyHours: 1 })
  })

  it('keeps the other shapes', () => {
    expect(parseCron('17 */6 * * *')).toEqual({ minute: 17, everyHours: 6 })
    expect(parseCron(' 5 3 * * * ')).toEqual({ minute: 5, everyHours: 24 })
  })

  it('returns null for any other cron', () => {
    for (const cron of ['', '17 * * *', '60 * * * *', '17 * * * 1', '*/5 * * * *', '17 1,13 * * *', '17 */0 * * *', '17 24 * * *', null]) {
      expect(parseCron(cron)).toBeNull()
    }
  })
})

describe('the next scrape', () => {
  it('is due 330 minutes after the newest scrape that counts started', () => {
    expect(scrapeMinutes(6, 30)).toBe(330)
  })

  it('is due from due_from while that lies ahead', () => {
    const s = schedule({})
    expect(nextScrape(s, 'live', NOW)).toEqual({ kind: 'due-from', at: s.due_from })
  })

  it('is due now at or after due_from, and when due_from is null', () => {
    expect(nextScrape(schedule({ due_from: iso(NOW) }), 'live', NOW)).toEqual({ kind: 'due-now' })
    expect(nextScrape(schedule({ due_from: iso(NOW - HOUR) }), 'live', NOW)).toEqual({ kind: 'due-now' })
    expect(nextScrape(schedule({ due_from: null }), 'live', NOW)).toEqual({ kind: 'due-now' })
  })

  it('does not exist in demo and mock data', () => {
    expect(nextScrape(schedule({}), 'demo', NOW)).toEqual({ kind: 'none' })
    expect(nextScrape(schedule({}), 'mock', NOW)).toEqual({ kind: 'none' })
    expect(nextScrape(loadTelemetry().schedule, loadTelemetry().mode, NOW)).toEqual({ kind: 'none' })
  })

  it('reads as the strip cell and as a sentence', () => {
    const at = '2026-12-08T12:47:42Z'
    expect(nextScrapeShort({ kind: 'due-from', at }, 'live')).toBe('due from 12:47 UTC')
    expect(nextScrapeShort({ kind: 'due-now' }, 'live')).toBe('due now')
    expect(nextScrapeShort({ kind: 'none' }, 'demo')).toBe('none (demo data)')
    expect(nextScrapeShort({ kind: 'none' }, 'mock')).toBe('none (mock data)')
    expect(nextScrapeSentence({ kind: 'due-from', at })).toBe(
      "Next scrape: due from Dec 8 12:47 UTC, at GitHub's next hourly trigger after that.",
    )
    expect(nextScrapeSentence({ kind: 'due-now' })).toBe("Next scrape: due now, at GitHub's next hourly trigger.")
    expect(nextScrapeSentence({ kind: 'none' })).toBeNull()
  })
})

describe('STALE', () => {
  it('is true without a scrape that counts and after more than 3 x cadence_hours', () => {
    expect(isStale(schedule({ last_counting_run_at: null }), 'live', NOW)).toBe(true)
    expect(isStale(schedule({ last_counting_run_at: iso(NOW - 18 * HOUR - 1000) }), 'live', NOW)).toBe(true)
    expect(isStale(schedule({ last_counting_run_at: 'not a time' }), 'live', NOW)).toBe(true)
  })

  it('is false within 3 x cadence_hours', () => {
    expect(isStale(schedule({ last_counting_run_at: iso(NOW - 17 * HOUR - 59 * 60_000) }), 'live', NOW)).toBe(false)
    expect(isStale(schedule({ last_counting_run_at: iso(NOW - 18 * HOUR) }), 'live', NOW)).toBe(false)
    expect(isStale(schedule({ cadence_hours: 8, last_counting_run_at: iso(NOW - 20 * HOUR) }), 'live', NOW)).toBe(false)
  })

  it('is false outside live mode', () => {
    expect(isStale(schedule({ last_counting_run_at: null }), 'demo', NOW)).toBe(false)
    expect(isStale(schedule({ last_counting_run_at: null }), 'mock', NOW)).toBe(false)
  })

  it('has a title with the hours of 3 x cadence_hours', () => {
    expect(staleTitle(6)).toBe('No scrape that counts has started in the last 18 hours. Prices may be older than usual.')
  })
})

describe('the scrapes of one round', () => {
  const newestRun = (attempted: number, trips_checked: number): LookupStats => {
    const found = Math.floor(attempted * 0.6)
    return {
      attempted, found, empty: attempted - found, invalid: 0, errors: 0, follow_ups: 0,
      trips_checked, trips_priced: Math.floor(trips_checked * 0.8),
      median_answer_ms: 800, stop_reason: 'request_budget', loop_seconds: 1100,
    }
  }

  it('counts the searches per trip of the newest run', () => {
    // 363 trips at 248 searches for 130 trips are 692.5 searches: three runs of at most 250.
    expect(scrapesPerRound(363, 250, newestRun(248, 130))).toBe(3)
    expect(scrapesPerRound(363, 250, newestRun(130, 130))).toBe(2)
    expect(scrapesPerRound(363, 100, newestRun(130, 130))).toBe(4)
  })

  it('takes two searches per trip without telemetry and after a run that checked no trip', () => {
    expect(scrapesPerRound(363, 250, null)).toBe(3)
    expect(scrapesPerRound(363, 250, newestRun(5, 0))).toBe(3)
    expect(scrapesPerRound(375, 250, null)).toBe(3)
    expect(scrapesPerRound(376, 250, null)).toBe(4)
  })

  it('is at least one', () => {
    expect(scrapesPerRound(100, 250, newestRun(120, 100))).toBe(1)
    expect(scrapesPerRound(0, 250, null)).toBe(1)
  })

  it('does not round an exact number of scrapes up', () => {
    // 22 x 50 / (22 x 50) is 1, but 22 x (50 / 22) / 50 is 1.0000000000000002.
    expect(scrapesPerRound(22, 50, newestRun(50, 22))).toBe(1)
  })
})
