import { describe, expect, it } from 'vitest'
import type { RunRecord } from '../../types/bundles'
import { loadTelemetry } from '../../test/fixtures'
import { runHistory } from './history'

const { current } = loadTelemetry()
const run = (p50: number, p95: number): RunRecord => ({ ...current, latency_ms: { n: 9, avg: p50, p50, p95, max: p95 } })
const untimed: RunRecord = { ...current, latency_ms: { n: 0, avg: 0, p50: 0, p95: 0, max: 0 } }
const history = (runs: RunRecord[]) => runHistory(runs, 400, 100)

describe('the history of the runs', () => {
  it.each([
    [900, ['0 s', '0.2 s', '0.4 s', '0.6 s', '0.8 s', '1 s']],
    [2400, ['0 s', '0.5 s', '1 s', '1.5 s', '2 s', '2.5 s']],
    [4100, ['0 s', '1 s', '2 s', '3 s', '4 s', '5 s']],
    [31_000, ['0 s', '10 s', '20 s', '30 s', '40 s']],
  ])('has a scale in round seconds from 0 to above the slowest answer of %i ms', (p95, texts) => {
    const { ticks } = history([run(500, p95)])
    expect(ticks.map((t) => t.text)).toEqual(texts)
    expect(ticks[0].y).toBe(100)
    expect(ticks.at(-1)?.y).toBe(0)
  })

  it('gives every run the same room and draws both answer times on one scale', () => {
    const { runs, lines } = history([run(1000, 2000), run(500, 2500), run(0, 1250)])
    expect(runs.map((r) => Math.round(r.x))).toEqual([67, 200, 333])
    expect(lines.p50.path).toBe('M66.7 60.0L200.0 80.0L333.3 100.0')
    expect(lines.p95.path).toBe('M66.7 20.0L200.0 0.0L333.3 50.0')
  })

  it('leaves a gap for a run without a timed request, and a dot where a run has no neighbour', () => {
    const { lines } = history([run(1000, 2000), run(1000, 2000), untimed, run(1000, 2000), untimed])
    expect(lines.p50.path).toBe('M40.0 50.0L120.0 50.0')
    expect(lines.p50.dots).toEqual([{ x: 280, y: 50 }])
    expect(lines.p50.end).toBeNull()
  })

  it('names the lines at the newest run, far enough apart to read', () => {
    const apart = history([run(1000, 2000)]).lines
    expect([apart.p50.end, apart.p95.end]).toEqual([{ x: 200, y: 50, labelY: 50 }, { x: 200, y: 0, labelY: 0 }])
    const close = history([run(1000, 1050)]).lines
    expect(close.p95.end!.labelY).toBeLessThan(close.p95.end!.y)
    expect(close.p50.end!.labelY - close.p95.end!.labelY).toBeCloseTo(16)
  })

  it('keeps a scale without any answer time', () => {
    expect(history([untimed]).ticks.map((t) => t.text)).toEqual(['0 s', '0.2 s', '0.4 s', '0.6 s', '0.8 s', '1 s'])
  })
})
