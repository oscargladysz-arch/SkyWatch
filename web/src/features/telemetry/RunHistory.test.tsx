import { fireEvent, render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it } from 'vitest'
import type { RunRecord } from '../../types/bundles'
import { loadTelemetry } from '../../test/fixtures'
import { RunHistory } from './RunHistory'

const { current } = loadTelemetry()
const run = (started_at: string, change: Partial<RunRecord> = {}): RunRecord => ({
  ...current,
  run_id: started_at,
  started_at,
  status: 'HEALTHY',
  latency_ms: { n: 9, avg: 900, p50: 800, p95: 2400, max: 3000 },
  lookups: { ...current.lookups, found: 70, attempted: 90 },
  ...change,
})
const runs = [
  run('2026-12-07T19:17:42Z'),
  run('2026-12-08T01:17:42Z', { status: 'ERROR', latency_ms: { n: 0, avg: 0, p50: 0, p95: 0, max: 0 }, lookups: { ...current.lookups, found: 0, attempted: 5 } }),
  run('2026-12-08T07:17:42Z', { status: 'DEGRADED' }),
]
const pick = () => screen.getByRole('slider', { name: 'Run' })
const readout = () => screen.queryByTestId('run-readout')

describe('RunHistory', () => {
  it('names its lines and counts the runs by health', () => {
    render(<RunHistory runs={runs} />)
    expect(screen.getAllByRole('listitem').map((li) => li.textContent)).toEqual([
      'Typical answer time (p50)',
      'Slow answers (p95)',
      '1 healthy',
      '1 degraded',
      '1 error',
    ])
  })

  it('writes the newest answer times at the end of the lines, and the first and last day below', () => {
    render(<RunHistory runs={runs} />)
    const chart = screen.getByTestId('run-chart')
    expect(chart).toHaveTextContent('800 ms p50')
    expect(chart).toHaveTextContent('2.4 s p95')
    expect(chart).toHaveTextContent('Dec 7')
    expect(chart).toHaveTextContent('Dec 8')
  })

  it('has no text at the end of the lines when the newest run has no answer time', () => {
    render(<RunHistory runs={runs.slice(0, 2)} />)
    expect(screen.getByTestId('run-chart')).not.toHaveTextContent('p50')
  })

  it('reads one run at a time with the arrow keys, the newest first', async () => {
    const user = userEvent.setup()
    render(<RunHistory runs={runs} />)
    expect(readout()).toBeNull()
    await user.tab()
    expect(pick()).toHaveFocus()
    expect(readout()).toHaveTextContent('Dec 8, 07:17 UTC800 ms p502.4 s p95Degraded, 70 of 90 searches found a price')
    expect(pick()).toHaveAttribute('aria-valuetext', 'Dec 8, 07:17 UTC: 800 ms p50, 2.4 s p95. Degraded, 70 of 90 searches found a price')
    fireEvent.change(pick(), { target: { value: '1' } })
    expect(readout()).toHaveTextContent('Dec 8, 01:17 UTCn/a p50n/a p95Error, 0 of 5 searches found a price')
    await user.tab()
    expect(readout()).toBeNull()
  })

  it('shows the run under the pointer until the pointer leaves', () => {
    render(<RunHistory runs={runs} />)
    pick().getBoundingClientRect = () => ({ left: 100, width: 300, top: 0, height: 200, right: 400, bottom: 200, x: 100, y: 0, toJSON: () => ({}) })
    fireEvent.pointerMove(pick(), { clientX: 120 })
    expect(readout()).toHaveTextContent('Dec 7, 19:17 UTC')
    fireEvent.pointerMove(pick(), { clientX: 399 })
    expect(readout()).toHaveTextContent('Dec 8, 07:17 UTC')
    fireEvent.pointerLeave(pick())
    expect(readout()).toBeNull()
  })
})
