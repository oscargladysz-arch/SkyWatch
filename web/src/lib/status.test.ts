import { describe, expect, it } from 'vitest'
import type { LookupStats } from '../types/bundles'
import { loadTelemetry } from '../test/fixtures'
import { PROVIDER_NAMES, PROVIDER_TONE, STOP_REASON_TEXT, cx, providerName, reasonText, stopReasonText, whatToExpect } from './status'

const telemetry = loadTelemetry()

describe('source status', () => {
  it('has a tone for every provider status', () => {
    expect(PROVIDER_TONE).toEqual({ ok: 'HEALTHY', blocked: 'DEGRADED', error: 'ERROR', disabled: 'NEUTRAL' })
  })

  it('names Kiwi.com, the one provider, and shows any other key as it is', () => {
    expect(providerName('kiwi')).toBe('Kiwi.com')
    expect(providerName('other_source')).toBe('other_source')
    expect(providerName('toString')).toBe('toString')
    expect(Object.keys(PROVIDER_NAMES)).toEqual(Object.keys(telemetry.providers))
  })
})

describe('health reasons', () => {
  it('names the source and says in words why it stopped a run', () => {
    expect(reasonText('kiwi blocked the run: http_block after 64 requests')).toBe('Kiwi.com blocked the run after 64 requests (HTTP block)')
    expect(reasonText('kiwi blocked the run: bot_check after 1 request')).toBe('Kiwi.com blocked the run after 1 request (bot check)')
    expect(reasonText('kiwi blocked the run: redirect after 3 requests')).toBe('Kiwi.com blocked the run after 3 requests (redirect)')
    expect(reasonText('kiwi failed: 5 failed requests in a row; last: HTTP 502')).toBe('Kiwi.com failed: 5 failed requests in a row; last: HTTP 502')
  })

  it('shows any other reason as it is, starting with a capital', () => {
    expect(reasonText("internal error: KeyError: 'REK'")).toBe("Internal error: KeyError: 'REK'")
    expect(reasonText('12 searches and none found a price')).toBe('12 searches and none found a price')
    expect(reasonText('')).toBe('')
  })
})

describe('stop reasons', () => {
  it('reads every stop reason in words, and null as an unfinished run', () => {
    expect(STOP_REASON_TEXT).toEqual({
      all_checked: 'every trip was checked',
      time_budget: 'time limit reached',
      request_budget: 'search limit reached',
      error_streak: 'too many errors in a row',
      http_block: 'the source blocked the run',
      redirect: 'the source redirected the run',
      bot_check: 'the source asked for a bot check',
      disabled: 'searches are switched off',
    })
    expect(stopReasonText('all_checked')).toBe('every trip was checked')
    expect(stopReasonText(null)).toBe('the searches did not finish')
  })
})

describe('what to expect', () => {
  const settings = { searches_per_scrape: 250, min_baseline_days: 7, fare_ttl_hours: 168 }
  const newestRun = (attempted: number, trips_checked: number): LookupStats => ({ ...telemetry.lookups, attempted, trips_checked })
  const lines = (...args: Parameters<typeof whatToExpect>) => whatToExpect(...args).map(({ name, value }) => `${name}: ${value}`)

  it('counts the scrapes of a round from the searches per trip of the newest run', () => {
    // 400 trips at three searches each are 1,200 searches: five runs of at most 250.
    expect(lines(400, settings, newestRun(240, 80))).toEqual([
      'First answer: within about 5 scrapes',
      'Later checks: every 5 to 6 scrapes, the best deals every time',
      'Deal scores and alerts: after about 36 scrapes, none before day 8',
      'Old prices: gone with the next scrape after 7 days',
    ])
  })

  it('says that every scrape checks every trip, and nothing about later checks, when one scrape is enough', () => {
    expect(lines(100, settings, newestRun(240, 120))).toEqual([
      'First answer: every scrape checks every trip',
      'Deal scores and alerts: after about 8 scrapes, none before day 8',
      'Old prices: gone with the next scrape after 7 days',
    ])
  })

  it('takes two searches per trip without telemetry and after a run that checked no trip', () => {
    const twoSearches = [
      'First answer: within about 4 scrapes',
      'Later checks: every 4 to 5 scrapes, the best deals every time',
      'Deal scores and alerts: after about 29 scrapes, none before day 8',
      'Old prices: gone with the next scrape after 7 days',
    ]
    expect(lines(400, settings, null)).toEqual(twoSearches)
    expect(lines(400, settings, newestRun(5, 0))).toEqual(twoSearches)
    expect(lines(400, settings, newestRun(0, 0))).toEqual(twoSearches)
  })

  it('writes a single day in the singular', () => {
    expect(lines(400, { ...settings, min_baseline_days: 1, fare_ttl_hours: 24 }, null).slice(2)).toEqual([
      'Deal scores and alerts: after about 5 scrapes, none before day 2',
      'Old prices: gone with the next scrape after 1 day',
    ])
  })
})

describe('cx', () => {
  it('joins the truthy class names', () => {
    expect(cx('a', false, null, undefined, 'b')).toBe('a b')
  })
})
