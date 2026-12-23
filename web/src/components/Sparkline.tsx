import type { Sparkline as SparklineData } from '../types/bundles'
import { formatUsd, plural } from '../lib/format'

interface SparklineProps {
  data: SparklineData | null
  /** The usual price (baseline median), drawn as a dashed line. */
  median: number | null
  /** The current price (end marker); null for a trip without a price. */
  current: number | null
  /** Accessible subject, e.g. "Long weekend in Reykjavik". */
  subject: string
  width?: number
  height?: number
}

/**
 * Compact price history: one small dot per day with a price, a dashed line at the usual price, and the
 * current price as a larger dot at the right end, which is the run day. A trip is not checked every day,
 * so days can be without a price: a solid line joins neighbouring days only, and a fainter one leads
 * across the gaps to the current price. One day with a price is no history yet.
 */
export function Sparkline({ data, median, current, subject, width = 172, height = 44 }: SparklineProps) {
  const values = data?.values ?? []
  const observed = values.filter((v): v is number => v !== null)
  if (observed.length < 2) {
    return <span className="text-xs text-ink-2">No price history yet</span>
  }

  const pad = 6
  const domain = [...observed]
  if (median !== null) domain.push(median)
  if (current !== null) domain.push(current)
  let lo = Math.min(...domain)
  let hi = Math.max(...domain)
  if (hi - lo < 1) {
    lo -= 1
    hi += 1
  }
  const n = values.length
  const x = (i: number) => (n === 1 ? width - pad : pad + (i * (width - 2 * pad)) / (n - 1))
  const y = (v: number) => pad + (1 - (v - lo) / (hi - lo)) * (height - 2 * pad)

  const at = (i: number, v: number) => `${x(i).toFixed(1)} ${y(v).toFixed(1)}`
  const seen = values.flatMap((v, i) => (v === null ? [] : [{ i, v }]))
  const trail = seen.map((p) => at(p.i, p.v))
  if (current !== null) trail.push(at(n - 1, current))
  // Neighbouring days with a price, as pairs of points; a day without a neighbour is only its dot.
  const steps = seen.flatMap((p, k) => {
    const next = seen[k + 1]
    return next?.i === p.i + 1 ? [`M${at(p.i, p.v)}L${at(next.i, next.v)}`] : []
  })

  const label =
    `${subject}: daily lowest price over ${plural(n, 'day')}` +
    (median !== null ? `, usually ${formatUsd(median)}` : '') +
    (current !== null ? `, now ${formatUsd(current)}` : '')

  return (
    <svg
      role="img"
      aria-label={label}
      width={width}
      height={height}
      viewBox={`0 0 ${width} ${height}`}
      className="block max-w-full"
    >
      <title>{label}</title>
      {median !== null && <line x1="0" x2={width} y1={y(median)} y2={y(median)} strokeWidth="1.25" strokeDasharray="5 4" className="stroke-ink-2" />}
      <g fill="none" strokeLinecap="round" strokeLinejoin="round" className="stroke-near">
        {trail.length > 1 && <path data-part="trail" d={`M${trail.join('L')}`} opacity={0.45} />}
        {steps.length > 0 && <path data-part="steps" d={steps.join('')} strokeWidth="2" />}
      </g>
      {seen.map((p) => (
        <circle key={p.i} data-part="seen" cx={x(p.i)} cy={y(p.v)} r="2" className="fill-near" />
      ))}
      {current !== null && <circle data-part="current" cx={x(n - 1)} cy={y(current)} r="5" stroke="#fff" strokeWidth="2" className="fill-route" />}
    </svg>
  )
}
