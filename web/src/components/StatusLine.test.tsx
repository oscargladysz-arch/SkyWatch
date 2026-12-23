import { act, render, screen, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { SummaryBundle, TelemetryDoc } from '../types/bundles'
import { DataError } from '../lib/data'
import { statusLine } from '../lib/statusLine'
import { loadSummary, loadTelemetry } from '../test/fixtures'
import { stubWindowWidth } from '../test/windowWidth'
import { StatusLine } from './StatusLine'

const NOW = Date.parse('2026-12-23T18:35:00Z')
const summary: SummaryBundle = { ...loadSummary(), mode: 'live' }
const base = loadTelemetry()
const telemetry: TelemetryDoc = {
  ...base,
  mode: 'live',
  health: { ...base.health, status: 'HEALTHY', reasons: [] },
  schedule: {
    ...base.schedule,
    cadence_hours: 6,
    last_run_at: '2026-12-23T18:15:00Z',
    last_counting_run_at: '2026-12-23T18:15:00Z',
    due_from: '2026-12-23T23:45:00Z',
  },
}
const line = () => screen.getByRole('region', { name: 'Status' })

beforeEach(() => {
  vi.useFakeTimers({ now: NOW })
})
afterEach(() => {
  vi.useRealTimers()
  vi.unstubAllGlobals()
})

describe('StatusLine', () => {
  it('says health, searches and prices in full sentences and leads to the Health page with one link', () => {
    render(<StatusLine summary={summary} telemetry={telemetry} error={null} />)
    const words = statusLine(summary, telemetry, null, NOW)
    expect(line()).toHaveTextContent('Healthy')
    for (const { text, wide = '' } of [...words.health, ...words.searches!, ...words.prices]) expect(line()).toHaveTextContent(`${text}${wide}.`)
    expect(within(line()).getAllByRole('link').map((a) => [a.textContent, a.getAttribute('href')])).toEqual([['Open health', '#telemetry']])
  })

  it('shortens to one paragraph on a narrow page', () => {
    stubWindowWidth(1023)
    render(<StatusLine summary={summary} telemetry={telemetry} error={null} />)
    const { word, short } = statusLine(summary, telemetry, null, NOW)
    expect(line()).toHaveTextContent(`${word}. ${short}`)
    expect(line()).not.toHaveTextContent('found a price')
    expect(within(line()).getByRole('link', { name: 'Open health' })).toHaveAttribute('href', '#telemetry')
  })

  it('keeps its times up to date', () => {
    render(<StatusLine summary={summary} telemetry={telemetry} error={null} />)
    expect(line()).toHaveTextContent('Last scrape 20 min ago')
    act(() => void vi.advanceTimersByTime(5 * 60_000))
    expect(line()).toHaveTextContent('Last scrape 25 min ago')
  })

  it('keeps the prices when telemetry is loading or missing', () => {
    const { rerender } = render(<StatusLine summary={summary} telemetry={null} error={null} />)
    expect(line()).toHaveTextContent('Loading the newest run…')
    rerender(<StatusLine summary={summary} telemetry={null} error={new DataError('telemetry.json', 'missing', 500, 'HTTP 500')} />)
    expect(line()).toHaveTextContent('Health data unavailable')
    expect(line()).toHaveTextContent(`${summary.stats.trips_with_fares} of ${summary.stats.trips_total} trips have a price`)
  })
})
