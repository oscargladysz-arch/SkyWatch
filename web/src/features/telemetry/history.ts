/** The places of the run history chart (ARCHITECTURE.md §10.9; pure, tested): one column per run, answer times in seconds. */
import type { RunRecord } from '../../types/bundles'

export interface Point {
  x: number
  y: number
}

export interface HistoryLine {
  /** Runs next to each other, joined; a run without a timed request leaves a gap. */
  path: string
  /** Runs without a timed neighbour. */
  dots: Point[]
  /** The newest run, null when it has no answer time. `labelY` keeps the names of the two lines apart. */
  end: (Point & { labelY: number }) | null
}

export interface History {
  ticks: Array<{ text: string; y: number }>
  runs: Array<{ x: number; p50: number | null; p95: number | null }>
  /** The room of one run. */
  slot: number
  lines: Record<'p50' | 'p95', HistoryLine>
}

/** The least distance of two lines of text, in px. */
const LABEL_GAP = 16

/** The smallest of 0.1, 0.2, 0.5, 1, 2, 5, 10 … that reaches `max` in at most five steps. */
function stepFor(max: number): number {
  for (let power = -1; ; power++) {
    for (const digit of [1, 2, 5]) {
      const step = digit * 10 ** power
      if (step * 5 >= max) return step
    }
  }
}

export function runHistory(records: readonly RunRecord[], width: number, height: number): History {
  const slowest = Math.max(...records.map((r) => (r.latency_ms.n > 0 ? r.latency_ms.p95 / 1000 : 0)))
  const max = slowest || 1
  const step = stepFor(max)
  const steps = Math.ceil(max / step)
  const y = (seconds: number) => height * (1 - seconds / (steps * step))
  const slot = width / records.length
  const runs = records.map(({ latency_ms: l }, i) => ({
    x: (i + 0.5) * slot,
    p50: l.n > 0 ? y(l.p50 / 1000) : null,
    p95: l.n > 0 ? y(l.p95 / 1000) : null,
  }))

  const line = (series: 'p50' | 'p95'): HistoryLine => {
    let path = ''
    const dots: Point[] = []
    runs.forEach(({ x, [series]: at }, i) => {
      if (at === null) return
      const joined = runs[i - 1] !== undefined && runs[i - 1][series] !== null
      const followed = runs[i + 1] !== undefined && runs[i + 1][series] !== null
      if (joined || followed) path += `${joined ? 'L' : 'M'}${x.toFixed(1)} ${at.toFixed(1)}`
      else dots.push({ x, y: at })
    })
    const last = runs.at(-1)
    const at = last?.[series] ?? null
    return { path, dots, end: last === undefined || at === null ? null : { x: last.x, y: at, labelY: at } }
  }

  const lines = { p50: line('p50'), p95: line('p95') }
  const { p50, p95 } = { p50: lines.p50.end, p95: lines.p95.end }
  if (p50 && p95 && p50.y - p95.y < LABEL_GAP) {
    const middle = (p50.y + p95.y) / 2
    p95.labelY = middle - LABEL_GAP / 2
    p50.labelY = middle + LABEL_GAP / 2
  }
  return {
    ticks: Array.from({ length: steps + 1 }, (_, i) => ({ text: `${Number((i * step).toFixed(1))} s`, y: y(i * step) })),
    runs,
    slot,
    lines,
  }
}
