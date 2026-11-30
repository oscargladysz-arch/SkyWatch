import { CartesianGrid, Line, LineChart, type TooltipContentProps, Tooltip, XAxis, YAxis } from 'recharts'
import type { HealthStatus, RunRecord } from '../../types/bundles'
import { HealthBadge } from '../../components/ui'
import { formatLatency, formatPct, formatUtc, formatUtcShort } from '../../lib/format'

/** Categorical slots 1 + 2 of the validated dataviz palette (dark steps; CVD ΔE 27.5 on #0D1422). */
export const AVG_COLOR = '#338ced'
export const P95_COLOR = '#e76624'
const SURFACE = '#0D1422'
const GRID = '#1E293B'
const AXIS = '#2B3953'
const TICK = { fill: '#7A8AA3', fontSize: 11, fontFamily: '"JetBrains Mono", ui-monospace, monospace' }

interface Datum {
  t: string
  avg: number | null
  p95: number | null
  status: HealthStatus
  success: number
  requests: number
}

function toData(runs: readonly RunRecord[]): Datum[] {
  return runs.map((r) => ({
    t: r.started_at,
    // A run with no timed requests has no latency: leave a gap instead of plotting 0 ms.
    avg: r.latency_ms.n > 0 ? r.latency_ms.avg : null,
    p95: r.latency_ms.n > 0 ? r.latency_ms.p95 : null,
    status: r.status,
    success: r.success_pct,
    requests: r.requests.total,
  }))
}

function ChartTooltip({ active, payload }: TooltipContentProps) {
  if (!active || !payload?.length) return null
  const d = payload[0].payload as Datum
  return (
    <div className="glass min-w-44 rounded-md px-2.5 py-2 text-2xs text-ink-2 shadow-xl">
      <div className="num mb-1 text-ink">{formatUtc(d.t)}</div>
      <div className="flex items-center gap-2">
        <span className="h-0.5 w-3 rounded" style={{ background: AVG_COLOR }} />
        <span className="num text-xs font-bold text-ink">{formatLatency(d.avg)}</span>
        <span>avg</span>
      </div>
      <div className="flex items-center gap-2">
        <span className="h-0.5 w-3 rounded" style={{ background: P95_COLOR }} />
        <span className="num text-xs font-bold text-ink">{formatLatency(d.p95)}</span>
        <span>p95</span>
      </div>
      <div className="mt-1 flex items-center gap-2">
        <HealthBadge status={d.status} />
        <span className="num">
          {formatPct(d.success)} of {d.requests}
        </span>
      </div>
    </div>
  )
}

/** Value at the end of each line (direct label), nothing elsewhere. */
function endLabel(series: 'avg' | 'p95', lastIndex: number, color: string) {
  return function EndLabel(props: { x?: number | string; y?: number | string; index?: number; value?: unknown }) {
    if (props.index !== lastIndex || typeof props.value !== 'number') return <g />
    const x = Number(props.x)
    const y = Number(props.y)
    return (
      <g>
        <circle cx={x} cy={y} r={4} fill={color} stroke={SURFACE} strokeWidth={2} />
        <text x={x + 8} y={y + 4} fill="#E2E8F0" fontSize={11} fontFamily={TICK.fontFamily}>
          {series} {Math.round(props.value)}
        </text>
      </g>
    )
  }
}

export function LatencyChart({ runs }: { runs: readonly RunRecord[] }) {
  const data = toData(runs)
  const last = data.length - 1
  const latest = data[last]
  return (
    <figure className="min-w-0">
      <figcaption className="mb-2 flex flex-wrap items-center gap-x-4 gap-y-1 text-2xs text-ink-2">
        <span className="inline-flex items-center gap-1.5">
          <span aria-hidden className="h-0.5 w-4 rounded" style={{ background: AVG_COLOR }} />
          Average
          {latest && <span className="num text-ink">{formatLatency(latest.avg)}</span>}
        </span>
        <span className="inline-flex items-center gap-1.5">
          <span aria-hidden className="h-0.5 w-4 rounded" style={{ background: P95_COLOR }} />
          P95
          {latest && <span className="num text-ink">{formatLatency(latest.p95)}</span>}
        </span>
        <span className="text-ink-3">ms per API request · last {data.length} runs · every value is also in the runs table</span>
      </figcaption>
      <div className="h-60 w-full">
        <LineChart
          responsive
          data={data}
          style={{ width: '100%', height: '100%' }}
          margin={{ top: 10, right: 64, bottom: 4, left: 0 }}
          accessibilityLayer
        >
          <CartesianGrid vertical={false} stroke={GRID} strokeWidth={1} />
          <XAxis
            dataKey="t"
            tickFormatter={formatUtcShort}
            stroke={AXIS}
            tick={TICK}
            tickLine={false}
            minTickGap={48}
            interval="preserveStartEnd"
          />
          <YAxis stroke={AXIS} tick={TICK} tickLine={false} axisLine={false} width={44} allowDecimals={false} />
          <Tooltip content={ChartTooltip} cursor={{ stroke: '#7A8AA3', strokeWidth: 1 }} isAnimationActive={false} />
          <Line
            type="monotone"
            dataKey="avg"
            name="Average"
            stroke={AVG_COLOR}
            strokeWidth={2}
            dot={false}
            activeDot={{ r: 4, stroke: SURFACE, strokeWidth: 2, fill: AVG_COLOR }}
            isAnimationActive={false}
            label={endLabel('avg', last, AVG_COLOR)}
          />
          <Line
            type="monotone"
            dataKey="p95"
            name="P95"
            stroke={P95_COLOR}
            strokeWidth={2}
            dot={false}
            activeDot={{ r: 4, stroke: SURFACE, strokeWidth: 2, fill: P95_COLOR }}
            isAnimationActive={false}
            label={endLabel('p95', last, P95_COLOR)}
          />
        </LineChart>
      </div>
    </figure>
  )
}
