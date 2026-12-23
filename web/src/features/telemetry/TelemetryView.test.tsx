import { act, render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { FreshnessCounts, LookupStats, ProviderHealth, RunRecord, Schedule, SummaryBundle, TelemetryDoc } from '../../types/bundles'
import { DataError } from '../../lib/data'
import { formatUtc } from '../../lib/format'
import { reasonText } from '../../lib/status'
import { loadSummary, loadTelemetry } from '../../test/fixtures'
import TelemetryView from './TelemetryView'

const summary = loadSummary()
const telemetry = loadTelemetry()

const NOW = Date.parse('2026-12-08T09:31:42Z')
const MINUTE = 60_000
const HOUR = 60 * MINUTE

const KIWI: ProviderHealth = {
  status: 'ok',
  last_ok_at: '2026-12-08T07:22:42Z',
  last_error: null,
  requests: { total: 1252, ok: 1250, errors: 2, http_429: 0 },
  latency_ms: { n: 1252, avg: 887, p50: 810, p95: 1760, max: 12_600 },
}

const LOOKUPS: LookupStats = {
  attempted: 1240,
  found: 1150,
  empty: 80,
  invalid: 3,
  errors: 7,
  follow_ups: 12,
  trips_checked: 620,
  trips_priced: 601,
  median_answer_ms: 1240,
  stop_reason: 'time_budget',
  loop_seconds: 741.5,
}

/** The searches of a run that ended before the first one. */
const NO_LOOKUPS: LookupStats = {
  attempted: 0,
  found: 0,
  empty: 0,
  invalid: 0,
  errors: 0,
  follow_ups: 0,
  trips_checked: 0,
  trips_priced: 0,
  median_answer_ms: 0,
  stop_reason: null,
  loop_seconds: 0,
}

interface ViewProps {
  view?: SummaryBundle
  error?: DataError | null
  onRetry?: () => void
}

function renderView(doc: TelemetryDoc | null = telemetry, { view = summary, error = null, onRetry = () => {} }: ViewProps = {}) {
  return render(<TelemetryView telemetry={doc} summary={view} telemetryError={error} onRetry={onRetry} />)
}

/** The section headed by `name`. */
const part = (name: string) => screen.getByRole('region', { name })

/** The names and values of a section, line by line. */
const facts = (name: string) => {
  const values = within(part(name)).getAllByRole('definition').map((dd) => dd.textContent)
  return within(part(name)).getAllByRole('term').map((dt, i) => [dt.textContent, values[i]])
}

/** The cells of the table of a section, row by row, the header first. */
const tableRows = (name: string) =>
  within(part(name))
    .getAllByRole('row')
    .map((row) => [...row.children].map((cell) => cell.textContent))

const live = (schedule: Partial<Schedule>): TelemetryDoc => ({ ...telemetry, mode: 'live', schedule: { ...telemetry.schedule, ...schedule } })

const SEARCHES = 'Searches in the newest run'
const FRESH = 'How fresh the prices are'
const PER_TRIP = 'Per trip, as of the newest run that saved its prices'
const OFTEN = 'How often prices are checked'
const EXPECT = 'What to expect'
const RUNS = 'Runs, newest first'

describe('TelemetryView', () => {
  beforeEach(() => {
    vi.useFakeTimers({ toFake: ['Date', 'setInterval', 'clearInterval'] })
    vi.setSystemTime(NOW)
  })
  afterEach(() => vi.useRealTimers())

  it('has the health as its title and every part under its heading, and speaks of searches', () => {
    renderView()
    expect(screen.getByRole('heading', { level: 2 })).toHaveTextContent('Healthy')
    expect(screen.getAllByRole('heading', { level: 3 }).map((h) => h.textContent)).toEqual([
      `The last ${telemetry.runs.length} runs`,
      SEARCHES,
      'Kiwi.com',
      FRESH,
      PER_TRIP,
      'Coverage',
      OFTEN,
      EXPECT,
      RUNS,
    ])
    expect(screen.getByTestId('telemetry-view')).not.toHaveTextContent(/lookup/i)
  })

  describe('the head of the page', () => {
    const head = () => screen.getByRole('heading', { level: 2 }).closest('header') as HTMLElement
    const reasons = ['kiwi blocked the run: http_block after 14 requests', '12 searches and none found a price']

    it('tells about the newest run and gives the reasons in words', () => {
      const current = { ...telemetry.current, duration_s: 289.0, mode: 'live' as const }
      renderView({ ...telemetry, current, health: { status: 'DEGRADED', reasons } })
      expect(within(head()).getByRole('heading')).toHaveTextContent('Degraded')
      expect(within(head()).getAllByRole('listitem').map((li) => li.textContent)).toEqual([
        'Kiwi.com blocked the run after 14 requests (HTTP block)',
        '12 searches and none found a price',
      ])
      expect(head()).toHaveTextContent('The newest run started Dec 8, 07:17 UTC (2 h 14 min ago) and took 4 min 49 s, in live mode.')
    })

    it('has no next scrape and is never stale with demo data', () => {
      renderView()
      expect(head()).not.toHaveTextContent('Next scrape:')
      expect(head()).not.toHaveTextContent('No scrape that counts')
    })

    it('says when the next scrape of live data is due', () => {
      renderView(live({ last_counting_run_at: new Date(NOW - 2 * HOUR).toISOString(), due_from: '2026-12-08T12:47:42Z' }))
      expect(head()).toHaveTextContent("Next scrape: due from Dec 8, 12:47 UTC, at GitHub's next hourly trigger after that.")
      expect(head()).not.toHaveTextContent('No scrape that counts')
    })

    it('says that live data is stale, also next to another problem', () => {
      const stale = live({ cadence_hours: 4, last_counting_run_at: null, due_from: null })
      const { unmount } = renderView(stale)
      expect(within(head()).getByRole('heading')).toHaveTextContent('Stale')
      expect(head()).toHaveTextContent('No scrape that counts has started in the last 12 hours. Prices may be older than usual.')
      expect(head()).toHaveTextContent("Next scrape: due now, at GitHub's next hourly trigger.")
      unmount()
      renderView({ ...stale, health: { status: 'ERROR', reasons } })
      expect(within(head()).getByRole('heading')).toHaveTextContent('Error, stale')
    })

    it('keeps the ages up to date while the page is open', () => {
      renderView({ ...telemetry, providers: { kiwi: KIWI } })
      act(() => vi.advanceTimersByTime(MINUTE))
      expect(head()).toHaveTextContent('(2 h 15 min ago)')
      expect(facts('Kiwi.com')[0]).toEqual(['Last answer', '2 h 10 min ago'])
    })
  })

  it('draws the history of the runs under their number', () => {
    const { unmount } = renderView()
    expect(within(part(`The last ${telemetry.runs.length} runs`)).getByTestId('run-chart')).toBeInTheDocument()
    unmount()
    renderView({ ...telemetry, runs: [telemetry.current] })
    expect(within(part('The last run')).getByTestId('run-chart')).toBeInTheDocument()
  })

  it('counts the searches of the newest run and says why they stopped', () => {
    renderView({ ...telemetry, lookups: LOOKUPS })
    expect(within(part(SEARCHES)).getAllByRole('listitem').map((li) => li.textContent)).toEqual([
      '1,150 Found a price',
      '80 Nothing that fits',
      '3 Not accepted',
      '7 Errors',
    ])
    expect(facts(SEARCHES)).toEqual([
      ['Searches', '1,240'],
      ['Extra searches', '12'],
      ['Trips checked', '620, 601 with a price'],
      ['Median answer time', '1.2 s'],
      ['Stopped', 'time limit reached'],
      ['Time used', '12 min 22 s'],
    ])
  })

  it('has a median answer time only when a search was answered', () => {
    const answeredOnce = { ...NO_LOOKUPS, attempted: 6, empty: 1, errors: 5, median_answer_ms: 420, stop_reason: 'error_streak' as const }
    const { unmount } = renderView({ ...telemetry, lookups: answeredOnce })
    expect(facts(SEARCHES)).toContainEqual(['Median answer time', '420 ms'])
    unmount()
    renderView({ ...telemetry, lookups: { ...answeredOnce, attempted: 5, empty: 0, median_answer_ms: 0 } })
    expect(facts(SEARCHES)).toContainEqual(['Median answer time', 'n/a'])
  })

  it('shows a run that ended before its first search', () => {
    const view = { ...summary, stats: { ...summary.stats, trips_total: 400 }, settings: { ...summary.settings, searches_per_scrape: 250 } }
    renderView({ ...telemetry, lookups: NO_LOOKUPS }, { view })
    expect(facts(SEARCHES)).toEqual([
      ['Searches', '0'],
      ['Extra searches', '0'],
      ['Trips checked', '0'],
      ['Median answer time', 'n/a'],
      ['Stopped', 'the searches did not finish'],
      ['Time used', '0 s'],
    ])
    expect(facts(EXPECT)[0]).toEqual(['First answer', 'within about 4 scrapes'])
  })

  it.each([
    ['ok', 'OK. The source answered in the newest run.'],
    ['blocked', 'Blocked. The source stopped the newest run (HTTP block, redirect or bot check). The run still counts for the schedule.'],
    ['error', 'Error. Nothing was answered in the newest run. The next hourly run tries again.'],
    ['disabled', 'Off. Searches are switched off (not on a GitHub-hosted runner, or in the settings).'],
  ] as const)('explains the source status %s', (status, sentence) => {
    renderView({ ...telemetry, providers: { kiwi: { ...KIWI, status } } })
    expect(part('Kiwi.com')).toHaveTextContent(sentence)
  })

  it('gives each key of providers its own part with its readouts', () => {
    const other: ProviderHealth = {
      status: 'error',
      last_ok_at: null,
      last_error: 'HTTP 502',
      requests: { total: 3, ok: 2, errors: 1, http_429: 1 },
      latency_ms: { n: 0, avg: 0, p50: 0, p95: 0, max: 0 },
    }
    renderView({ ...telemetry, providers: { other_source: other, kiwi: KIWI } })

    expect(within(part('Kiwi.com')).getByText('2 h 9 min ago')).toHaveAttribute('title', 'Dec 8, 07:22 UTC')
    expect(facts('Kiwi.com')).toEqual([
      ['Last answer', '2 h 9 min ago'],
      ['Last error', 'none'],
      ['Requests', '1,252: 1,250 OK, 2 errors'],
      ['Too many requests (HTTP 429)', '0'],
      ['Answer time, typical (p50)', '810 ms'],
      ['Answer time, slow (p95)', '1.8 s'],
      ['Longest answer', '12.6 s'],
    ])
    expect(facts('other_source')).toEqual([
      ['Last answer', 'never'],
      ['Last error', 'HTTP 502'],
      ['Requests', '3: 2 OK, 1 error'],
      ['Too many requests (HTTP 429)', '1'],
      ['Answer time, typical (p50)', 'n/a'],
      ['Answer time, slow (p95)', 'n/a'],
      ['Longest answer', 'n/a'],
    ])
  })

  it('shows the freshness over all trips, and per slot in the order of the calendar', () => {
    const all: FreshnessCounts = {
      trips_total: 1240,
      trips_with_price: 1015,
      checked_1d: 300,
      checked_3d: 800,
      checked_7d: 1101,
      never_checked: 52,
      last_try_failed: 9,
      median_age_hours: 5.5,
    }
    const [first, second] = summary.calendar.slots
    const by_slot = {
      'break_8@winter-2026': { ...all, trips_with_price: 0, median_age_hours: null },
      'break_11@winter-2026': all,
      [second.id]: { ...all, trips_total: 55, trips_with_price: 40, checked_7d: 50, never_checked: 5, last_try_failed: 1, median_age_hours: 47.9 },
      [first.id]: { ...all, trips_total: 15, trips_with_price: 12, checked_7d: 14, never_checked: 3, last_try_failed: 4, median_age_hours: 60 },
    }
    renderView({ ...telemetry, freshness: { ...all, by_slot } })
    expect(facts(FRESH)).toEqual([
      ['Trips with a price', '1,015 of 1,240'],
      ['Checked in the last 24 hours', '300'],
      ['Checked in the last 3 days', '800'],
      ['Checked in the last 7 days', '1,101'],
      ['Never checked', '52'],
      ['Last check failed', '9'],
      ['Median age of prices', '5.5 h'],
    ])
    expect(tableRows(PER_TRIP)).toEqual([
      ['Trip', 'Trips', 'With a price', 'Checked in 7 days', 'Never checked', 'Last check failed', 'Median age'],
      [first.label, '15', '12', '14', '3', '4', '2.5 days'],
      [second.label, '55', '40', '50', '5', '1', '47.9 h'],
      ['break_11@winter-2026', '1,240', '1,015', '1,101', '52', '9', '5.5 h'],
      ['break_8@winter-2026', '1,240', '0', '1,101', '52', '9', 'n/a'],
    ])
  })

  it('has no median age while no trip has a price', () => {
    renderView({ ...telemetry, freshness: { ...telemetry.freshness!, trips_with_price: 0, median_age_hours: null } })
    expect(facts(FRESH)).toContainEqual(['Median age of prices', 'n/a'])
  })

  it('says when the freshness is not known yet', () => {
    renderView({ ...telemetry, freshness: null })
    expect(part(FRESH)).toHaveTextContent('Freshness is not known yet. It appears after the first scrape that saves its prices.')
    expect(screen.queryByRole('region', { name: PER_TRIP })).not.toBeInTheDocument()
  })

  it('shows the coverage of nations and trips, also after a run that failed before it counted them', () => {
    const c = telemetry.coverage
    const none = Object.fromEntries(Object.keys(c).map((k) => [k, 0])) as unknown as typeof c
    for (const doc of [telemetry, { ...telemetry, coverage: none, baseline_maturity_pct: 0 }]) {
      const { unmount } = renderView(doc)
      const rows = within(part('Coverage')).getAllByTestId('coverage-row').map((r) => r.textContent)
      expect(rows).toEqual([
        `Deal scores${c.live}`,
        `Warming up${c.warming_up}`,
        `No price${c.no_data}`,
        `Through a gateway city${c.gateway_mapped}`,
        `With a price${c.trips_with_fares}`,
        `With a deal score${c.trips_verified}`,
        `Warming up${c.trips_warming}`,
      ])
      expect(within(part('Coverage')).getAllByRole('heading', { level: 4 }).map((h) => h.textContent)).toEqual([
        `Nations, of ${c.nations_total}`,
        `Trips, of ${c.trips_total}`,
      ])
      expect(part('Coverage')).toHaveTextContent(`Deal scores are ready for ${telemetry.baseline_maturity_pct}% of the trips with a price.`)
      unmount()
    }
  })

  it('states the schedule and which scrapes count', () => {
    renderView()
    expect([...part(OFTEN).querySelectorAll('p')].map((p) => p.textContent)).toEqual([
      'SkyWatch looks for new prices about every 6 hours. GitHub starts the scrape workflow at minute 17 of every hour, but it starts only one to five of these 24 hourly runs a day, so the time between scrapes varies.',
      'A scheduled run scrapes only when the newest scrape that counts started at least 5 h 30 min ago. Otherwise it ends within seconds and changes nothing. A run you start by hand always scrapes.',
      'A scrape counts when its searches were answered, when the source stopped it, or when searching was switched off. A run that got no answer at all does not count, so the next hourly run tries again.',
    ])
  })

  it('names the cron of another schedule', () => {
    renderView(live({ cron: '0 */6 * * *', cadence_hours: 4, tolerance_minutes: 45 }))
    expect(part(OFTEN)).toHaveTextContent(
      'SkyWatch looks for new prices about every 4 hours. GitHub starts the scrape workflow on the schedule 0 */6 * * * (UTC), but it does not start every scheduled run, so the time between scrapes varies.',
    )
    expect(part(OFTEN)).toHaveTextContent('A scheduled run scrapes only when the newest scrape that counts started at least 3 h 15 min ago.')
  })

  it('says what to expect from the searches of the newest run and the settings', () => {
    const settings = { ...summary.settings, searches_per_scrape: 250, min_baseline_days: 7, fare_ttl_hours: 168 }
    const view = { ...summary, settings, stats: { ...summary.stats, trips_total: 400 } }
    // 400 trips at three searches each are 1,200 searches: five runs of at most 250.
    renderView({ ...telemetry, lookups: { ...LOOKUPS, attempted: 240, trips_checked: 80 } }, { view })
    expect(facts(EXPECT)).toEqual([
      ['First answer', 'within about 5 scrapes'],
      ['Later checks', 'every 5 to 6 scrapes, the best deals every time'],
      ['Deal scores and alerts', 'after about 36 scrapes, none before day 8'],
      ['Old prices', 'gone with the next scrape after 7 days'],
    ])
  })

  it('lists the runs newest first, with n/a for the answer times of a run without a request', () => {
    const newest: RunRecord = {
      ...telemetry.current,
      run_id: '2026-12-08T07:17:42Z',
      started_at: '2026-12-08T07:17:42Z',
      duration_s: 745.5,
      mode: 'live',
      status: 'DEGRADED',
      latency_ms: KIWI.latency_ms,
      by_provider: { kiwi: { status: 'blocked', requests: KIWI.requests, latency_ms: KIWI.latency_ms } },
      lookups: { ...LOOKUPS, stop_reason: 'http_block' },
      reasons: [],
      notes: [],
      deals_found: 7,
      alerts_sent: 2,
    }
    const older: RunRecord = {
      ...newest,
      run_id: '2026-12-08T01:17:42Z',
      started_at: '2026-12-08T01:17:42Z',
      duration_s: 2,
      status: 'ERROR',
      latency_ms: { n: 0, avg: 0, p50: 0, p95: 0, max: 0 },
      by_provider: {},
      lookups: NO_LOOKUPS,
      deals_found: 0,
      alerts_sent: 0,
    }
    renderView({ ...telemetry, runs: [older, newest] })
    const [head, ...rows] = tableRows(RUNS)
    expect(head).toEqual(['Started (UTC)', 'Took', 'Mode', 'Health', 'Source', 'Searches', 'Checked', 'Priced', 'p50 / p95', 'Deals', 'Alerts', 'Stop'])
    expect(rows).toEqual([
      ['Dec 8, 07:17', '12 min 26 s', 'live', 'Degraded', 'Kiwi.com blocked', '1,150 of 1,240', '620', '601', '810 ms / 1.8 s', '7', '2', 'the source blocked the run'],
      ['Dec 8, 01:17', '2 s', 'live', 'Error', '', '0 of 0', '0', '0', 'n/a', '0', '0', 'the searches did not finish'],
    ])
  })

  it('opens a run to its reasons and notes', async () => {
    const user = userEvent.setup()
    renderView()
    const runs = part(RUNS)
    const rows = within(runs).getAllByTestId('run-row')
    expect(rows).toHaveLength(telemetry.runs.length)

    const index = telemetry.runs.findIndex((r) => r.notes.length > 0 && r.reasons.length > 0)
    const run = telemetry.runs[index]
    const row = rows[telemetry.runs.length - 1 - index]
    const toggle = within(row).getByRole('button', { name: formatUtc(run.started_at).replace(' UTC', '') })
    expect(toggle).toHaveAttribute('aria-expanded', 'false')
    await user.click(toggle)
    expect(toggle).toHaveAttribute('aria-expanded', 'true')
    const details = within(runs).getByTestId(`run-details-${run.run_id}`)
    for (const text of [...run.reasons.map(reasonText), ...run.notes]) expect(within(details).getByText(text)).toBeInTheDocument()
    await user.click(toggle)
    expect(within(runs).getByTestId(`run-details-${run.run_id}`)).not.toBeVisible()

    await user.click(within(rows[0]).getByRole('button'))
    expect(within(within(runs).getByTestId(`run-details-${telemetry.current.run_id}`)).getByText('No notes')).toBeInTheDocument()
  })

  it('explains missing telemetry and offers a retry', () => {
    const onRetry = vi.fn<() => void>()
    renderView(null, { error: new DataError('telemetry.json', 'missing', 404, 'Loading telemetry.json failed with HTTP 404'), onRetry })
    expect(screen.getByText("The health data isn't available right now.")).toBeInTheDocument()
    expect(screen.getByText('Loading telemetry.json failed with HTTP 404')).toBeInTheDocument()
    screen.getByRole('button', { name: 'Try again' }).click()
    expect(onRetry).toHaveBeenCalledOnce()
  })

  it('says Loading telemetry… while telemetry loads', () => {
    renderView(null)
    expect(screen.getByText('Loading telemetry…')).toBeInTheDocument()
  })
})
