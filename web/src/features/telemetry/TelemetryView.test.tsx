import { act, render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { FreshnessCounts, LookupStats, ProviderHealth, RunRecord, Schedule, SummaryBundle, TelemetryDoc } from '../../types/bundles'
import { DataError } from '../../lib/data'
import { formatUtc } from '../../lib/format'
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
const part = (name: string) => screen.getByRole('heading', { name, level: 2 }).closest('section') as HTMLElement

const listItems = (section: HTMLElement) => within(section).getAllByRole('listitem').map((li) => li.textContent)

/** The cells of the table of a section, row by row, the header first. */
const tableRows = (section: HTMLElement) =>
  within(section)
    .getAllByRole('row')
    .map((row) => [...row.children].map((cell) => cell.textContent))

const live = (schedule: Partial<Schedule>): TelemetryDoc => ({ ...telemetry, mode: 'live', schedule: { ...telemetry.schedule, ...schedule } })

describe('TelemetryView', () => {
  beforeEach(() => {
    vi.useFakeTimers({ toFake: ['Date', 'setInterval', 'clearInterval'] })
    vi.setSystemTime(NOW)
  })
  afterEach(() => vi.useRealTimers())

  it('has every part under its heading and speaks of searches', () => {
    renderView()
    expect(screen.getAllByRole('heading', { level: 2 }).map((h) => h.textContent)).toEqual([
      'Overview',
      'How often prices are checked',
      'Kiwi.com',
      'Searches in the newest run',
      'Freshness',
      'Coverage',
      'Latency trend',
      'Runs',
    ])
    expect(screen.getByTestId('telemetry-view')).not.toHaveTextContent(/lookup/i)
  })

  it('shows the health and the newest run in the overview', () => {
    const current = { ...telemetry.current, duration_s: 289.0, mode: 'live' as const }
    const reasons = ['kiwi blocked the run: http_block after 14 requests', '12 searches and none found a price']
    renderView({ ...telemetry, current, health: { status: 'DEGRADED', reasons } })
    const overview = part('Overview')
    expect(within(overview).getByText('Degraded')).toBeInTheDocument()
    expect(listItems(overview)).toEqual(reasons)
    expect(within(overview).getByText('Newest run: started Dec 8 07:17 UTC (2h 14m ago), took 289 s, mode live')).toBeInTheDocument()
  })

  it('states the schedule and which scrapes count', () => {
    renderView()
    const schedule = part('How often prices are checked')
    expect(schedule).toHaveTextContent(
      'SkyWatch looks for new prices about every 6 hours. GitHub starts the scrape workflow at minute 17 of every hour, but it starts only one to five of these 24 hourly runs a day, so the time between scrapes varies. A scheduled run scrapes only when the newest scrape that counts started at least 5 h 30 min ago. Otherwise it ends within seconds and changes nothing. A run you start by hand always scrapes.',
    )
    expect(
      within(schedule).getByText(
        'A scrape counts when its searches were answered, when the source stopped it, or when searching was switched off. A run that got no answer at all does not count, so the next hourly run tries again.',
      ),
    ).toBeInTheDocument()
    // Demo data has no next scrape and is never stale.
    expect(schedule).not.toHaveTextContent('Next scrape:')
    expect(schedule).not.toHaveTextContent('No scrape that counts')
  })

  it('says what to expect from the searches of the newest run and the settings, and nothing else', () => {
    const settings = { ...summary.settings, searches_per_scrape: 250, min_baseline_days: 7, fare_ttl_hours: 168 }
    const view = { ...summary, settings, stats: { ...summary.stats, trips_total: 400 } }
    // 400 trips at three searches each are 1,200 searches: five runs of at most 250.
    renderView({ ...telemetry, lookups: { ...LOOKUPS, attempted: 240, trips_checked: 80 } }, { view })
    const lines = [
      'First answer. Every trip gets its first answer within about 5 scrapes.',
      'Later checks. After that a trip is checked again about every 5 to 6 scrapes, the best deals in every scrape.',
      'Deal scores and alerts. They need a price on 7 earlier days: most trips have one after about 36 scrapes, none before day 8.',
      'Old prices. A price that was not confirmed for 7 days disappears with the next scrape.',
    ]
    const schedule = part('How often prices are checked')
    expect(within(schedule).getByRole('heading', { name: 'What to expect' })).toBeInTheDocument()
    expect(listItems(schedule)).toEqual(lines)
    const text = schedule.textContent ?? ''
    expect(text.slice(text.indexOf('What to expect'))).toBe(`What to expect${lines.join('')}`)
  })

  it('names the cron of another schedule, and shows the next scrape and STALE of live data', () => {
    renderView(live({ cron: '0 */6 * * *', cadence_hours: 4, tolerance_minutes: 45, last_counting_run_at: null, due_from: null }))
    const schedule = part('How often prices are checked')
    expect(schedule).toHaveTextContent(
      'SkyWatch looks for new prices about every 4 hours. GitHub starts the scrape workflow on the schedule 0 */6 * * * (UTC), but it does not start every scheduled run, so the time between scrapes varies. A scheduled run scrapes only when the newest scrape that counts started at least 3 h 15 min ago.',
    )
    expect(within(schedule).getByText("Next scrape: due now, at GitHub's next hourly trigger.")).toBeInTheDocument()
    expect(within(schedule).getByText('No scrape that counts has started in the last 12 hours. Prices may be older than usual.')).toBeInTheDocument()
    expect(within(part('Overview')).getByText('STALE')).toBeInTheDocument()
  })

  it('shows the next scrape of live data while it is not due', () => {
    renderView(live({ last_counting_run_at: new Date(NOW - 2 * HOUR).toISOString(), due_from: '2026-12-08T12:47:42Z' }))
    const schedule = part('How often prices are checked')
    expect(within(schedule).getByText("Next scrape: due from Dec 8 12:47 UTC, at GitHub's next hourly trigger after that.")).toBeInTheDocument()
    expect(schedule).not.toHaveTextContent('No scrape that counts')
  })

  it.each([
    ['ok', 'OK', 'The source answered in the newest run.'],
    ['blocked', 'Blocked', 'The source stopped the newest run (HTTP block, redirect or bot check). The run still counts for the schedule.'],
    ['error', 'Error', 'Nothing was answered in the newest run. The next hourly run tries again.'],
    ['disabled', 'Off', 'Searches are switched off (not on a GitHub-hosted runner, or in the settings).'],
  ] as const)('explains the source status %s', (status, label, sentence) => {
    renderView({ ...telemetry, providers: { kiwi: { ...KIWI, status } } })
    const source = part('Kiwi.com')
    expect(within(source).getByText(label)).toBeInTheDocument()
    expect(within(source).getByText(sentence)).toBeInTheDocument()
  })

  it('gives each key of providers its own panel with its readouts', () => {
    const other: ProviderHealth = {
      status: 'error',
      last_ok_at: null,
      last_error: 'HTTP 502',
      requests: { total: 3, ok: 2, errors: 1, http_429: 1 },
      latency_ms: { n: 0, avg: 0, p50: 0, p95: 0, max: 0 },
    }
    renderView({ ...telemetry, providers: { other_source: other, kiwi: KIWI } })

    expect(within(part('Kiwi.com')).getByText('2h 09m ago')).toHaveAttribute('title', 'Dec 8 07:22 UTC')
    expect(listItems(part('Kiwi.com'))).toEqual([
      'Last answer 2h 09m ago',
      'Last error: none',
      'Requests: 1,252 (1,250 OK, 2 errors, 0 HTTP 429)',
      'Latency p50 810 ms · p95 1.8 s · max 12.6 s',
    ])
    expect(listItems(part('other_source'))).toEqual([
      'Last answer never',
      'Last error: HTTP 502',
      'Requests: 3 (2 OK, 1 error, 1 HTTP 429)',
      'Latency n/a',
    ])
  })

  it('keeps the ages up to date while the page is open', () => {
    renderView({ ...telemetry, providers: { kiwi: KIWI } })
    act(() => vi.advanceTimersByTime(MINUTE))
    expect(part('Overview')).toHaveTextContent('(2h 15m ago)')
    expect(part('Kiwi.com')).toHaveTextContent('Last answer 2h 10m ago')
  })

  it('counts the searches of the newest run and says why they stopped', () => {
    renderView({ ...telemetry, lookups: LOOKUPS })
    const searches = part('Searches in the newest run')
    const values = within(searches).getAllByRole('definition').map((dd) => dd.textContent)
    expect(within(searches).getAllByRole('term').map((dt, i) => [dt.textContent, values[i]])).toEqual([
      ['Searches', '1,240'],
      ['Found a price', '1,150'],
      ['Nothing that fits', '80'],
      ['Not accepted', '3'],
      ['Errors', '7'],
    ])
    expect(listItems(searches)).toEqual([
      'Trips checked 620, with a price 601',
      'Extra searches 12',
      'Median answer time 1.2 s',
      'Stopped: time limit reached',
      'Time used 741.5 s',
    ])
    expect(within(searches).queryByRole('table')).not.toBeInTheDocument()
  })

  it('has a median answer time only when a search was answered', () => {
    const answeredOnce = { ...NO_LOOKUPS, attempted: 6, empty: 1, errors: 5, median_answer_ms: 420, stop_reason: 'error_streak' as const }
    const { unmount } = renderView({ ...telemetry, lookups: answeredOnce })
    expect(listItems(part('Searches in the newest run'))).toContain('Median answer time 420 ms')
    unmount()
    renderView({ ...telemetry, lookups: { ...answeredOnce, attempted: 5, empty: 0, median_answer_ms: 0 } })
    expect(listItems(part('Searches in the newest run'))).toContain('Median answer time n/a')
  })

  it('shows a run that ended before its first search', () => {
    const view = { ...summary, stats: { ...summary.stats, trips_total: 400 }, settings: { ...summary.settings, searches_per_scrape: 250 } }
    renderView({ ...telemetry, lookups: NO_LOOKUPS }, { view })
    expect(listItems(part('Searches in the newest run'))).toEqual([
      'Trips checked 0, with a price 0',
      'Extra searches 0',
      'Median answer time n/a',
      'Stopped: the searches did not finish',
      'Time used 0 s',
    ])
    expect(listItems(part('How often prices are checked'))[0]).toBe('First answer. Every trip gets its first answer within about 4 scrapes.')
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
    const freshness = part('Freshness')
    expect(listItems(freshness)).toEqual([
      'Trips with a price 1,015 of 1,240',
      'Checked in the last 24 hours / 3 days / 7 days 300 / 800 / 1,101',
      'Never checked 52',
      'Last check failed 9',
      'Median age of prices 5.5 h',
    ])
    expect(tableRows(freshness)).toEqual([
      ['Slot', 'Trips', 'With a price', 'Checked in 7 days', 'Never checked', 'Last check failed', 'Median age'],
      [first.label, '15', '12', '14', '3', '4', '2.5 days'],
      [second.label, '55', '40', '50', '5', '1', '47.9 h'],
      ['break_11@winter-2026', '1,240', '1,015', '1,101', '52', '9', '5.5 h'],
      ['break_8@winter-2026', '1,240', '0', '1,101', '52', '9', 'n/a'],
    ])
  })

  it('has no median age while no trip has a price', () => {
    renderView({ ...telemetry, freshness: { ...telemetry.freshness!, trips_with_price: 0, median_age_hours: null } })
    expect(listItems(part('Freshness'))).toContain('Median age of prices n/a')
  })

  it('says when the freshness is not known yet', () => {
    renderView({ ...telemetry, freshness: null })
    expect(within(part('Freshness')).getByText('Freshness is not known yet. It appears after the first scrape that saves its prices.')).toBeInTheDocument()
    expect(within(part('Freshness')).queryByRole('table')).not.toBeInTheDocument()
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
        `Watched through a gateway city${c.gateway_mapped}`,
        `With a price${c.trips_with_fares}`,
        `With a deal score${c.trips_verified}`,
        `Warming up${c.trips_warming}`,
      ])
      expect(part('Coverage')).toHaveTextContent(`Nations (of ${c.nations_total})`)
      expect(part('Coverage')).toHaveTextContent(`Trips (of ${c.trips_total})`)
      expect(part('Coverage')).toHaveTextContent(`Deal scores ready for ${telemetry.baseline_maturity_pct}% of priced trips`)
      unmount()
    }
  })

  it('captions the latency trend in seconds over the runs', () => {
    const { unmount } = renderView()
    expect(part('Latency trend')).toHaveTextContent(
      `Seconds per request · last ${telemetry.runs.length} runs · every value is also in the runs table`,
    )
    unmount()
    renderView({ ...telemetry, runs: [telemetry.current] })
    expect(part('Latency trend')).toHaveTextContent('Seconds per request · last 1 run · every value is also in the runs table')
    expect(part('Runs')).toHaveTextContent('1 run, newest first')
  })

  it('lists the runs newest first, with n/a for the latency of a run without a request', () => {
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
    const runs = part('Runs')
    expect(runs).toHaveTextContent('2 runs, newest first')
    expect(tableRows(runs)).toEqual([
      ['Started (UTC)', 'Took', 'Mode', 'Health', 'Source', 'Searches', 'Trips checked', 'With a price', 'Latency p50 / p95', 'Deals', 'Alerts', 'Stop'],
      ['Dec 8 07:17 UTC', '745.5 s', 'live', 'Degraded', 'Blocked', '1,150 of 1,240', '620', '601', '810 ms / 1.8 s', '7', '2', 'the source blocked the run'],
      ['Dec 8 01:17 UTC', '2 s', 'live', 'Error', '', '0 of 0', '0', '0', 'n/a', '0', '0', 'the searches did not finish'],
    ])
    expect(within(runs).getByTitle('Kiwi.com')).toHaveTextContent('Blocked')
  })

  it('opens a run to its reasons and notes', async () => {
    const user = userEvent.setup()
    renderView()
    const runs = part('Runs')
    const rows = within(runs).getAllByTestId('run-row')
    expect(rows).toHaveLength(telemetry.runs.length)

    const index = telemetry.runs.findIndex((r) => r.notes.length > 0 && r.reasons.length > 0)
    const run = telemetry.runs[index]
    const row = rows[telemetry.runs.length - 1 - index]
    const toggle = within(row).getByRole('button', { name: formatUtc(run.started_at) })
    expect(toggle).toHaveAttribute('aria-expanded', 'false')
    await user.click(toggle)
    expect(toggle).toHaveAttribute('aria-expanded', 'true')
    const details = within(runs).getByTestId(`run-details-${run.run_id}`)
    for (const text of [...run.reasons, ...run.notes]) expect(within(details).getByText(text)).toBeInTheDocument()
    await user.click(toggle)
    expect(within(runs).getByTestId(`run-details-${run.run_id}`)).not.toBeVisible()

    await user.click(within(rows[0]).getByRole('button'))
    expect(within(within(runs).getByTestId(`run-details-${telemetry.current.run_id}`)).getByText('No notes')).toBeInTheDocument()
  })

  it('explains missing telemetry and offers a retry', () => {
    const onRetry = vi.fn<() => void>()
    renderView(null, { error: new DataError('telemetry.json', 'missing', 404, 'Loading telemetry.json failed with HTTP 404'), onRetry })
    expect(screen.getByText("Telemetry isn't available right now.")).toBeInTheDocument()
    expect(screen.getByText('Loading telemetry.json failed with HTTP 404')).toBeInTheDocument()
    screen.getByRole('button', { name: 'Try again' }).click()
    expect(onRetry).toHaveBeenCalledOnce()
  })

  it('says Loading telemetry… while telemetry loads', () => {
    renderView(null)
    expect(screen.getByText('Loading telemetry…')).toBeInTheDocument()
  })
})
