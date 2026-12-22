import { act, render, screen, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { Schedule, TelemetryDoc } from '../types/bundles'
import { DataError, fetchJson } from '../lib/data'
import { formatPct, formatUtc, plural } from '../lib/format'
import { loadSummary, loadTelemetry } from '../test/fixtures'
import { TelemetryStrip } from './TelemetryStrip'

const summary = loadSummary()
const demo = loadTelemetry()

// A fixed clock: the newest run of the test data started 2h 14m before it.
const NOW = Date.parse('2026-12-08T09:31:42Z')
const MINUTE = 60_000
const HOUR = 60 * MINUTE
const iso = (ms: number) => new Date(ms).toISOString().replace('.000Z', 'Z')
const LAST_RUN = iso(NOW - 2 * HOUR - 14 * MINUTE)
const DUE_FROM = iso(NOW + 3 * HOUR + 30 * MINUTE)

/** The test telemetry as a live document whose newest run counts. */
function live(schedule: Partial<Schedule> = {}, patch: Partial<TelemetryDoc> = {}): TelemetryDoc {
  return {
    ...demo,
    mode: 'live',
    schedule: { ...demo.schedule, last_run_at: LAST_RUN, last_counting_run_at: LAST_RUN, due_from: DUE_FROM, ...schedule },
    ...patch,
  }
}

function renderStrip(telemetry: TelemetryDoc | null, telemetryError: DataError | null = null, active = false) {
  return render(<TelemetryStrip summary={summary} telemetry={telemetry} telemetryError={telemetryError} active={active} />)
}

/** The cell of the strip whose label is `label`. */
const cell = (label: string) => screen.getByText(label, { selector: 'dt' }).parentElement as HTMLElement

describe('TelemetryStrip', () => {
  beforeEach(() => {
    vi.useFakeTimers({ toFake: ['Date', 'setInterval', 'clearInterval'] })
    vi.setSystemTime(NOW)
  })
  afterEach(() => {
    vi.useRealTimers()
    vi.unstubAllGlobals()
  })

  it('shows the demo document without STALE and without a next scrape', () => {
    renderStrip(demo)
    expect(within(cell('Health')).getByText('Healthy')).toBeInTheDocument()
    expect(screen.queryByText('STALE')).not.toBeInTheDocument()
    expect(within(cell('Last scrape')).getByText(formatUtc(demo.schedule.last_run_at))).toBeInTheDocument()
    expect(within(cell('Next scrape')).getByText('none (demo data)')).toBeInTheDocument()
    expect(cell('Next scrape')).not.toHaveTextContent("at GitHub's next hourly trigger")
    expect(cell('Next scrape')).not.toHaveAttribute('title')
    expect(within(cell('Source')).getByText('Kiwi.com')).toBeInTheDocument()
    expect(within(cell('Source')).getByText('OK')).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'Open Telemetry & Health' })).toHaveAttribute('href', '#telemetry')
  })

  it('says none (mock data) for a mock document', () => {
    renderStrip({ ...demo, mode: 'mock' })
    expect(within(cell('Next scrape')).getByText('none (mock data)')).toBeInTheDocument()
  })

  it('shows the last scrape and the next one of a live document, with the full sentence in the title', () => {
    renderStrip(live())
    expect(within(cell('Last scrape')).getByText('2h 14m ago')).toBeInTheDocument()
    expect(within(cell('Last scrape')).getByText('Dec 8 07:17 UTC')).toBeInTheDocument()
    const next = cell('Next scrape')
    expect(within(next).getByText('due from 13:01 UTC')).toBeInTheDocument()
    expect(within(next).getByText("at GitHub's next hourly trigger")).toBeInTheDocument()
    expect(next).toHaveAttribute('title', "Next scrape: due from Dec 8 13:01 UTC, at GitHub's next hourly trigger after that.")
    expect(screen.queryByText('STALE')).not.toBeInTheDocument()
  })

  it('says due now when due_from has passed or is null', () => {
    const { unmount } = renderStrip(live({ due_from: iso(NOW - MINUTE) }))
    expect(within(cell('Next scrape')).getByText('due now')).toBeInTheDocument()
    expect(cell('Next scrape')).toHaveAttribute('title', "Next scrape: due now, at GitHub's next hourly trigger.")
    unmount()
    renderStrip(live({ due_from: null }))
    expect(within(cell('Next scrape')).getByText('due now')).toBeInTheDocument()
  })

  it('keeps time while the page is open', () => {
    renderStrip(live({ due_from: iso(NOW + MINUTE) }))
    expect(within(cell('Next scrape')).getByText('due from 09:32 UTC')).toBeInTheDocument()
    act(() => vi.advanceTimersByTime(MINUTE))
    expect(within(cell('Last scrape')).getByText('2h 15m ago')).toBeInTheDocument()
    expect(within(cell('Next scrape')).getByText('due now')).toBeInTheDocument()
  })

  it('shows STALE when the newest scrape that counts is older than 18 hours or missing', () => {
    const title = 'No scrape that counts has started in the last 18 hours. Prices may be older than usual.'
    const { unmount } = renderStrip(live({ last_counting_run_at: iso(NOW - 18 * HOUR - MINUTE) }))
    expect(within(cell('Health')).getByText('STALE')).toHaveAttribute('title', title)
    unmount()
    const again = renderStrip(live({ last_counting_run_at: null }))
    expect(within(cell('Health')).getByText('STALE')).toHaveAttribute('title', title)
    again.unmount()
    renderStrip(live({ last_counting_run_at: iso(NOW - 17 * HOUR - 59 * MINUTE) }))
    expect(screen.queryByText('STALE')).not.toBeInTheDocument()
  })

  it('shows the first health reason, with every reason in the title', () => {
    const reasons = ['kiwi blocked the run: http_block after 14 requests', '12 searches and none found a price']
    renderStrip({ ...demo, health: { status: 'DEGRADED', reasons } })
    const health = cell('Health')
    expect(within(health).getByText('Degraded')).toBeInTheDocument()
    expect(within(health).getByText(reasons[0])).toHaveAttribute('title', reasons.join('\n'))
    expect(health).not.toHaveTextContent(reasons[1])
  })

  it('shows how many searches found a price, the trips checked and why the searches stopped', () => {
    const lookups = { ...demo.lookups, attempted: 130, found: 118, trips_checked: 124, stop_reason: 'time_budget' as const }
    const { unmount } = renderStrip({ ...demo, lookups })
    expect(within(cell('Searches')).getByText('118 of 130 found a price')).toBeInTheDocument()
    expect(within(cell('Searches')).getByText('124 trips checked · time limit reached')).toBeInTheDocument()
    // A window 1280 px wide can cut the longest reason off.
    expect(cell('Searches')).toHaveAttribute('title', '124 trips checked · time limit reached')
    unmount()
    renderStrip({ ...demo, lookups: { ...lookups, attempted: 2, found: 0, trips_checked: 1, stop_reason: null } })
    expect(within(cell('Searches')).getByText('0 of 2 found a price')).toBeInTheDocument()
    expect(within(cell('Searches')).getByText('1 trip checked · the searches did not finish')).toBeInTheDocument()
  })

  it('opens Telemetry & Health also from the parts that take the pointer to show a title', () => {
    renderStrip(live({ last_counting_run_at: null }, { health: { status: 'DEGRADED', reasons: ['12 searches and none found a price'] } }))
    const strip = screen.getByRole('region', { name: 'Pipeline telemetry' })
    const titled = [...strip.querySelectorAll('[title]')]
    expect(titled.map((el) => el.querySelector('dt')?.textContent ?? el.textContent)).toEqual([
      'STALE',
      '12 searches and none found a price',
      'Next scrape',
      'Searches',
    ])
    for (const el of titled) expect(el.querySelector('a[href="#telemetry"]')).not.toBeNull()
    // The copies are for the pointer only: the keyboard and screen readers meet one link.
    expect(within(strip).getAllByRole('link')).toHaveLength(1)
  })

  it('shows the trips priced and the deal scores', () => {
    renderStrip(demo)
    const { stats } = summary
    expect(within(cell('Trips priced')).getByText(`${stats.trips_with_fares} of ${stats.trips_total}`)).toBeInTheDocument()
    expect(within(cell('Deal scores')).getByText(plural(stats.trips_verified, 'trip'))).toBeInTheDocument()
    expect(within(cell('Deal scores')).getByText(`${formatPct(stats.baseline_maturity_pct)} of priced trips`)).toBeInTheDocument()
  })

  it('names every provider in key order with its status, and says n/a without one', () => {
    const other = { ...demo.providers.kiwi, status: 'blocked' as const }
    const { unmount } = renderStrip({ ...demo, providers: { zz_source: other, ...demo.providers } })
    const source = cell('Source')
    expect(within(source).getByText('Kiwi.com · zz_source')).toBeInTheDocument()
    expect(within(source).getByText('OK')).toBeInTheDocument()
    expect(within(source).getByText('Blocked')).toBeInTheDocument()
    unmount()
    renderStrip({ ...demo, providers: {} })
    expect(within(cell('Source')).getByText('n/a')).toBeInTheDocument()
  })

  it('counts the prices checked in the last 24 hours from the clock of the page', () => {
    const checked = [0, 23 * HOUR + 59 * MINUTE, 24 * HOUR, 6 * 24 * HOUR].map((age) => iso(NOW - age))
    const arcs = checked.map((observed_at, i) => ({ ...summary.globe.arcs[i], observed_at }))
    const strip = (globeArcs: typeof arcs) => (
      <TelemetryStrip summary={{ ...summary, globe: { ...summary.globe, arcs: globeArcs } }} telemetry={demo} telemetryError={null} active={false} />
    )
    const { rerender } = render(strip(arcs))
    expect(within(cell('Trips priced')).getByText('2 checked in the last 24 hours')).toBeInTheDocument()
    act(() => vi.advanceTimersByTime(MINUTE))
    expect(within(cell('Trips priced')).getByText('1 checked in the last 24 hours')).toBeInTheDocument()
    rerender(strip([]))
    expect(cell('Trips priced')).not.toHaveTextContent('checked in the last 24 hours')
  })

  it('says Loading… in the telemetry cells while telemetry loads', () => {
    renderStrip(null)
    expect(screen.getAllByText('Loading…')).toHaveLength(5)
    for (const label of ['Health', 'Last scrape', 'Next scrape', 'Searches', 'Source']) {
      expect(within(cell(label)).getByText('Loading…')).toBeInTheDocument()
    }
    expect(within(cell('Trips priced')).getByText(`${summary.stats.trips_with_fares} of ${summary.stats.trips_total}`)).toBeInTheDocument()
    expect(within(cell('Deal scores')).getByText(plural(summary.stats.trips_verified, 'trip'))).toBeInTheDocument()
  })

  it('says Telemetry unavailable on an error and keeps the cells of the summary', () => {
    renderStrip(null, new DataError('telemetry.json', 'http', 500, 'Loading telemetry.json failed with HTTP 500'), true)
    expect(screen.getByText('Telemetry unavailable')).toBeInTheDocument()
    expect(screen.queryByText('Loading…')).not.toBeInTheDocument()
    for (const label of ['Last scrape', 'Next scrape', 'Searches', 'Source']) {
      expect(screen.queryByText(label, { selector: 'dt' })).not.toBeInTheDocument()
    }
    expect(within(cell('Trips priced')).getByText(`${summary.stats.trips_with_fares} of ${summary.stats.trips_total}`)).toBeInTheDocument()
    expect(cell('Trips priced')).toHaveTextContent('checked in the last 24 hours')
    expect(screen.getByRole('link', { name: 'Open Telemetry & Health' })).toHaveAttribute('aria-current', 'page')
  })

  it('says Telemetry is being upgraded for a telemetry.json of schema_version 1', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn<typeof fetch>(async () => ({ ok: true, status: 200, json: async () => ({ ...demo, schema_version: 1 }) }) as unknown as Response),
    )
    const error = await fetchJson<TelemetryDoc>('telemetry.json').then(
      () => null,
      (err: unknown) => err as DataError,
    )
    expect(error?.kind).toBe('upgrade')
    renderStrip(null, error)
    expect(screen.getByText('Telemetry is being upgraded')).toBeInTheDocument()
    expect(screen.queryByText('Telemetry unavailable')).not.toBeInTheDocument()
  })
})
