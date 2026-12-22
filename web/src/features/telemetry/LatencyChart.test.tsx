import { render, screen } from '@testing-library/react'
import type { ComponentType, ReactNode } from 'react'
import { expect, it, vi } from 'vitest'
import type { RunRecord } from '../../types/bundles'
import { loadTelemetry } from '../../test/fixtures'
import { LatencyChart } from './LatencyChart'

// jsdom gives a chart no size, so Recharts draws nothing: the stand-in keeps the data and opens the tooltip of every run.
const chart = vi.hoisted(() => ({ data: [] as Array<{ t: string }> }))
vi.mock('recharts', () => ({
  LineChart: ({ data, children }: { data: Array<{ t: string }>; children: ReactNode }) => {
    chart.data = data
    return <>{children}</>
  },
  Tooltip: ({ content: Content }: { content: ComponentType<{ active: boolean; payload: object[] }> }) =>
    chart.data.map((d) => (
      <div key={d.t} data-testid="tip">
        <Content active payload={[{ payload: d }]} />
      </div>
    )),
  CartesianGrid: () => null,
  Line: () => null,
  XAxis: () => null,
  YAxis: () => null,
}))

it('plots p50 and p95 in seconds, and leaves a gap for a run without a timed request', () => {
  const run = loadTelemetry().current
  const timed: RunRecord = { ...run, started_at: '2026-12-08T01:17:42Z', latency_ms: { n: 9, avg: 900, p50: 800, p95: 2400, max: 3000 }, lookups: { ...run.lookups, found: 70, attempted: 90 } }
  const none: RunRecord = { ...run, started_at: '2026-12-08T07:17:42Z', latency_ms: { n: 0, avg: 0, p50: 0, p95: 0, max: 0 } }
  render(<LatencyChart runs={[timed, none]} />)
  expect(chart.data).toMatchObject([{ p50: 0.8, p95: 2.4 }, { p50: null, p95: null }])
  const [first, second] = screen.getAllByTestId('tip')
  expect(first).toHaveTextContent(/800 ms\s*p50\s*2\.4 s\s*p95/)
  expect(first).toHaveTextContent('70 of 90 found a price')
  expect(second).toHaveTextContent(/n\/a\s*p50\s*n\/a\s*p95/)
})
