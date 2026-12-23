import { type PointerEvent, useRef, useState } from 'react'
import type { HealthStatus, RunRecord } from '../../types/bundles'
import { HealthIcon } from '../../components/ui'
import { formatLatency, formatUtc, formatUtcDay, plural } from '../../lib/format'
import { useElementSize } from '../../lib/hooks'
import { HEALTH_COLOR, HEALTH_LABEL, cx } from '../../lib/status'
import { runHistory } from './history'

const HEALTH_STATUSES: readonly HealthStatus[] = ['HEALTHY', 'DEGRADED', 'ERROR']
const SERIES = [
  { key: 'p50', name: 'Typical answer time (p50)', stroke: 'stroke-typical', fill: 'fill-typical', bg: 'bg-typical' },
  { key: 'p95', name: 'Slow answers (p95)', stroke: 'stroke-slow', fill: 'fill-slow', bg: 'bg-slow' },
] as const

/** The room of the scale on the left and of the names of the lines on the right, in px. */
const LEFT = 40
const RIGHT = 84
const TOP = 8
/** Below the plot: the bars of the run health, then the first and the last day. */
const BARS = 38
const DAYS = 58

const answerTime = (run: RunRecord, series: 'p50' | 'p95') => formatLatency(run.latency_ms.n > 0 ? run.latency_ms[series] : null)
const outcome = ({ status, lookups }: RunRecord) =>
  `${HEALTH_LABEL[status]}, ${lookups.found} of ${plural(lookups.attempted, 'search', 'searches')} found a price`

function Readout({ run, x, width }: { run: RunRecord; x: number; width: number }) {
  const left = x < width / 2
  return (
    <div
      aria-hidden
      data-testid="run-readout"
      className="pointer-events-none absolute top-0 z-10 flex flex-col gap-0.5 rounded-md border border-ink bg-hull px-3 py-2 text-xs whitespace-nowrap max-sm:whitespace-normal"
      style={left ? { left: x + 12 } : { right: width - x + 12 }}
    >
      <b>{formatUtc(run.started_at)}</b>
      {SERIES.map(({ key, bg }) => (
        <span key={key} className="flex items-center gap-2">
          <span className={cx('h-0.75 w-3', bg)} />
          <span>
            <b>{answerTime(run, key)}</b> {key}
          </span>
        </span>
      ))}
      <span className="flex items-center gap-1.5">
        <HealthIcon status={run.status} className="size-3.5" />
        {outcome(run)}
      </span>
    </div>
  )
}

/** How fast the source answered in each run, and how the run went, on one axis (ARCHITECTURE.md §10.9). */
export function RunHistory({ runs }: { runs: readonly RunRecord[] }) {
  const ref = useRef<HTMLDivElement>(null)
  const width = useElementSize(ref).width || 640
  const [picked, setPicked] = useState<number | null>(null)
  const height = width < 560 ? 130 : 200
  const plotWidth = Math.max(width - LEFT - RIGHT, 1)
  const { ticks, runs: places, slot, lines } = runHistory(runs, plotWidth, height)
  const last = runs.length - 1
  // After a refresh the list can be shorter than the run that was picked.
  const active = picked === null ? null : Math.min(picked, last)
  const shown = active ?? last
  const barWidth = Math.max(1, Math.min(24, slot - 2))

  const pickAt = (e: PointerEvent<HTMLInputElement>) => {
    const box = e.currentTarget.getBoundingClientRect()
    setPicked(Math.max(0, Math.min(last, Math.floor(((e.clientX - box.left) / box.width) * runs.length))))
  }

  return (
    <div className="flex flex-col gap-4">
      <ul className="flex flex-wrap gap-x-5 gap-y-1.5">
        {SERIES.map(({ key, name, bg }) => (
          <li key={key} className="flex items-center gap-2">
            <span aria-hidden className={cx('h-0.75 w-4', bg)} />
            {name}
          </li>
        ))}
        {HEALTH_STATUSES.map((s) => (
          <li key={s} className="flex items-center gap-1.5">
            <HealthIcon status={s} className="size-3.5" />
            {`${runs.filter((r) => r.status === s).length} ${HEALTH_LABEL[s].toLowerCase()}`}
          </li>
        ))}
      </ul>
      <div ref={ref} data-testid="run-chart" className="relative">
        <svg aria-hidden width="100%" height={TOP + height + DAYS + 4} className="block text-xs">
          <g transform={`translate(${LEFT} ${TOP})`}>
            {ticks.map(({ text, y }) => (
              <g key={text}>
                <line x2={plotWidth} y1={y} y2={y} className="stroke-line" />
                <text x="-10" y={y + 4} textAnchor="end" className="fill-ink-2">
                  {text}
                </text>
              </g>
            ))}
            {active !== null && <line x1={places[active].x} x2={places[active].x} y2={height + BARS} className="stroke-ink" />}
            {SERIES.map(({ key, stroke, fill }) => {
              const { path, dots, end } = lines[key]
              return (
                <g key={key}>
                  {path !== '' && <path d={path} fill="none" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" className={stroke} />}
                  {dots.map((d) => (
                    <circle key={d.x} cx={d.x} cy={d.y} r="2.5" className={fill} />
                  ))}
                  {end && (
                    <>
                      <circle cx={end.x} cy={end.y} r="5" strokeWidth="2" className={cx('stroke-hull', fill)} />
                      <text x={plotWidth + 10} y={end.labelY + 4} className="fill-ink">
                        <tspan fontWeight="bold">{answerTime(runs[last], key)}</tspan> {key}
                      </text>
                    </>
                  )}
                </g>
              )
            })}
            {runs.map((run, i) => {
              const tall = run.status === 'HEALTHY' ? 16 : 24
              return <rect key={run.run_id} x={places[i].x - barWidth / 2} y={height + BARS - tall} width={barWidth} height={tall} rx="1" fill={HEALTH_COLOR[run.status]} />
            })}
            <text x={plotWidth + 10} y={height + BARS - 4} className="fill-ink-2">
              Run health
            </text>
            <text y={height + DAYS} className="fill-ink-2">
              {formatUtcDay(runs[0].started_at)}
            </text>
            {runs.length > 1 && (
              <text x={plotWidth} y={height + DAYS} textAnchor="end" className="fill-ink-2">
                {formatUtcDay(runs[last].started_at)}
              </text>
            )}
          </g>
        </svg>
        {/* A native slider over the plot: the pointer, a finger and the arrow keys pick a run. */}
        <input
          type="range"
          aria-label="Run"
          aria-valuetext={`${formatUtc(runs[shown].started_at)}: ${answerTime(runs[shown], 'p50')} p50, ${answerTime(runs[shown], 'p95')} p95. ${outcome(runs[shown])}`}
          min={0}
          max={last}
          value={shown}
          onChange={(e) => setPicked(Number(e.target.value))}
          onFocus={() => setPicked((p) => p ?? last)}
          onBlur={() => setPicked(null)}
          onPointerMove={pickAt}
          onPointerLeave={(e) => {
            if (e.pointerType !== 'touch') setPicked(null)
          }}
          className="peer absolute m-0 cursor-crosshair touch-pan-y opacity-0"
          style={{ left: LEFT, top: 0, width: plotWidth, height: TOP + height + BARS }}
        />
        <span
          aria-hidden
          className="pointer-events-none absolute rounded-xs outline-offset-2 outline-ink peer-focus-visible:outline-2"
          style={{ left: LEFT, top: 0, width: plotWidth, height: TOP + height + BARS }}
        />
        {active !== null && <Readout run={runs[active]} x={LEFT + places[active].x} width={width} />}
      </div>
    </div>
  )
}
