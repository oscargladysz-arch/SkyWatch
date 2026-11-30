import { render, screen, within } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import { DataError } from '../../lib/data'
import { loadSummary, loadTelemetry } from '../../test/fixtures'
import TelemetryView from './TelemetryView'

const summary = loadSummary()
const telemetry = loadTelemetry()

describe('TelemetryView', () => {
  it('renders every observability panel from telemetry.json', () => {
    render(<TelemetryView telemetry={telemetry} summary={summary} telemetryError={null} onRetry={() => {}} />)
    const view = screen.getByTestId('telemetry-view')

    // Health overview + latency trend + providers.
    expect(within(view).getByRole('region', { name: 'Pipeline health' })).toBeInTheDocument()
    expect(within(view).getByRole('heading', { name: 'API latency trend' })).toBeInTheDocument()
    expect(within(view).getByRole('heading', { name: 'Travelpayouts' })).toBeInTheDocument()
    expect(within(view).getByRole('heading', { name: 'SerpApi' })).toBeInTheDocument()

    // SerpApi quota: X / 250 with the 180 guard cap shown.
    const q = telemetry.providers.serpapi.quota
    expect(screen.getByTestId('serp-quota')).toHaveTextContent(`${q.used_this_month} / ${q.provider_monthly_limit}`)
    expect(screen.getByRole('meter', { name: /serpapi searches/i })).toHaveAttribute('aria-valuenow', String(q.used_this_month))
    expect(screen.getByText(`${q.monthly_cap} cap`)).toBeInTheDocument()

    // One card per home airport, in canonical order.
    const cards = screen.getAllByTestId('airport-card')
    expect(cards).toHaveLength(6)
    expect(cards.map((c) => within(c).getByText(/^[A-Z]{3}$/).textContent)).toEqual(summary.settings.origins)

    // Coverage across all nations: four categories.
    const coverage = screen.getAllByTestId('coverage-row')
    expect(coverage.map((r) => r.textContent)).toEqual([
      `Live Fares${telemetry.coverage.live}`,
      `Warming Up${telemetry.coverage.warming_up}`,
      `Gateway Mapped${telemetry.coverage.gateway_mapped}`,
      `No Data${telemetry.coverage.no_data}`,
    ])
    expect(telemetry.coverage.live + telemetry.coverage.warming_up + telemetry.coverage.no_data).toBe(telemetry.coverage.nations_total)

    // Recent runs log: one row per run, newest first.
    const runRows = screen.getAllByTestId('run-row')
    expect(runRows).toHaveLength(telemetry.runs.length)
    expect(within(runRows[0]).getByText(telemetry.runs[telemetry.runs.length - 1].status)).toBeInTheDocument()
  })

  it('explains a missing telemetry.json and offers a retry', () => {
    const onRetry = vi.fn<() => void>()
    render(<TelemetryView telemetry={null} summary={summary} telemetryError={new DataError('telemetry.json', 404, 'Loading telemetry.json failed with HTTP 404')} onRetry={onRetry} />)
    expect(screen.getByText(/isn.t available/)).toBeInTheDocument()
    screen.getByRole('button', { name: /try again/i }).click()
    expect(onRetry).toHaveBeenCalled()
  })
})
