import { act, render, screen } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { TelemetryDoc } from '../types/bundles'
import { loadSummary, loadTelemetry } from '../test/fixtures'
import { TelemetryStrip } from './TelemetryStrip'

const summary = loadSummary()
const base = loadTelemetry()

function withRun(lastRunAt: string, status: TelemetryDoc['health']['status'] = 'HEALTHY'): TelemetryDoc {
  return {
    ...base,
    health: { status, reasons: status === 'HEALTHY' ? [] : ['3 HTTP 429 responses'] },
    schedule: { ...base.schedule, cron: '0 */6 * * *', cadence_hours: 6, last_run_at: lastRunAt },
  }
}

describe('TelemetryStrip', () => {
  beforeEach(() => {
    vi.useFakeTimers({ toFake: ['Date', 'setInterval', 'clearInterval'] })
    vi.setSystemTime(new Date('2026-11-30T08:30:00Z'))
  })
  afterEach(() => vi.useRealTimers())

  it('shows health, last scrape, cadence, countdown, latency, success, routes and maturity', () => {
    render(<TelemetryStrip summary={summary} telemetry={withRun('2026-11-30T06:15:04Z')} telemetryError={null} active={false} />)
    expect(screen.getByText('HEALTHY')).toBeInTheDocument()
    expect(screen.queryByText('STALE')).not.toBeInTheDocument()
    expect(screen.getByText('2h 14m ago')).toBeInTheDocument()
    expect(screen.getByText('Every 6h')).toBeInTheDocument()
    expect(screen.getByText('03:30:00')).toBeInTheDocument()
    expect(screen.getByText(`${base.current?.success_pct ?? NaN}%`)).toBeInTheDocument()
    expect(screen.getByText(summary.stats.routes_total.toLocaleString('en-US'))).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'Open Telemetry & Health' })).toHaveAttribute('href', '#telemetry')
  })

  it('counts down live to the next 0 */6 UTC slot', () => {
    render(<TelemetryStrip summary={summary} telemetry={withRun('2026-11-30T06:15:04Z')} telemetryError={null} active={false} />)
    act(() => {
      vi.advanceTimersByTime(5_000)
    })
    expect(screen.getByText('03:29:55')).toBeInTheDocument()
  })

  it('flags STALE when the last run is older than 2 x cadence, and shows DEGRADED', () => {
    render(<TelemetryStrip summary={summary} telemetry={withRun('2026-11-29T18:00:00Z', 'DEGRADED')} telemetryError={null} active />)
    expect(screen.getByText('DEGRADED')).toBeInTheDocument()
    expect(screen.getByText('STALE')).toBeInTheDocument()
  })

  it('degrades gracefully without telemetry', () => {
    render(<TelemetryStrip summary={summary} telemetry={null} telemetryError={null} active={false} />)
    expect(screen.getByText('Loading…')).toBeInTheDocument()
    expect(screen.getByText(`${summary.stats.baseline_maturity_pct}%`)).toBeInTheDocument()
  })
})
