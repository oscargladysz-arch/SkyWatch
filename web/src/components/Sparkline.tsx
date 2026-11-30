import type { Sparkline as SparklineData } from '../types/bundles'
import { formatUsd } from '../lib/format'

interface SparklineProps {
  data: SparklineData | null
  /** Prior median (baseline reference line). */
  median: number | null
  /** Current fare price (end marker). */
  current: number | null
  /** Route color for the current-price marker. */
  color: string
  /** Accessible subject, e.g. "JFK to Tokyo". */
  subject: string
  width?: number
  height?: number
}

const SURFACE = '#0D1422'

/**
 * Compact price history: daily lowest prices (gaps where a day had no observation),
 * a dashed reference line at the prior median, and the current price as the end dot.
 */
export function Sparkline({ data, median, current, color, subject, width = 96, height = 28 }: SparklineProps) {
  const values = data?.values ?? []
  const observed = values.filter((v): v is number => v !== null)
  if (observed.length === 0 && current === null) {
    return (
      <span className="inline-block text-2xs text-ink-3" style={{ width }} aria-label={`${subject}: no price history yet`}>
        no history
      </span>
    )
  }

  const pad = 3
  const domain = [...observed]
  if (median !== null) domain.push(median)
  if (current !== null) domain.push(current)
  let lo = Math.min(...domain)
  let hi = Math.max(...domain)
  if (hi - lo < 1) {
    lo -= 1
    hi += 1
  }
  const n = Math.max(values.length, 1)
  const x = (i: number) => (n === 1 ? width - pad : pad + (i * (width - 2 * pad)) / (n - 1))
  const y = (v: number) => pad + (1 - (v - lo) / (hi - lo)) * (height - 2 * pad)

  // Break the line at missing days instead of interpolating across them.
  const segments: string[] = []
  let seg = ''
  values.forEach((v, i) => {
    if (v === null) {
      if (seg) segments.push(seg)
      seg = ''
      return
    }
    seg += `${seg ? 'L' : 'M'}${x(i).toFixed(1)} ${y(v).toFixed(1)}`
  })
  if (seg) segments.push(seg)

  const endValue = current ?? observed[observed.length - 1]
  const endX = values.length ? x(values.length - 1) : width - pad
  const days = values.length
  const label =
    `${subject}: ${days} day price history` +
    (median !== null ? `, prior median ${formatUsd(median)}` : '') +
    (current !== null ? `, current ${formatUsd(current)}` : '')

  return (
    <svg
      role="img"
      aria-label={label}
      width={width}
      height={height}
      viewBox={`0 0 ${width} ${height}`}
      className="block overflow-visible"
    >
      <title>{label}</title>
      {median !== null && (
        <line
          x1={pad}
          x2={width - pad}
          y1={y(median)}
          y2={y(median)}
          stroke="#7A8AA3"
          strokeWidth={1}
          strokeDasharray="2 2"
          opacity={0.8}
        />
      )}
      {segments.map((d) => (
        <path key={d} d={d} fill="none" stroke="#94A3B8" strokeWidth={1.5} strokeLinejoin="round" strokeLinecap="round" />
      ))}
      {endValue !== undefined && (
        <circle cx={endX} cy={y(endValue)} r={3} fill={color} stroke={SURFACE} strokeWidth={1.5} />
      )}
    </svg>
  )
}
