/** Small shared primitives: badges, pills, status readouts. */
import { AlertOctagon, AlertTriangle, CheckCircle2, CircleSlash, Clock3 } from 'lucide-react'
import type { ReactNode } from 'react'
import type { HealthStatus, ProviderStatus } from '../types/bundles'
import { withAlpha } from '../lib/colors'
import { formatPriceDelta, formatPriceDeltaPrecise } from '../lib/format'
import { staleTitle } from '../lib/schedule'
import { HEALTH_COLOR, PROVIDER_LABEL, PROVIDER_TONE, cx } from '../lib/status'

const HEALTH_LABEL: Readonly<Record<HealthStatus, string>> = {
  HEALTHY: 'Healthy',
  DEGRADED: 'Degraded',
  ERROR: 'Error',
}

/**
 * The deal pill: "−26% vs usual" (whole percent, U+2212 for cheaper), colored by the trip's deal color.
 * `usual` is the baseline median when the caller has it.
 */
export function DeltaPill({
  dropPct,
  color,
  usual = null,
  size = 'sm',
}: {
  dropPct: number
  color: string
  usual?: number | null
  size?: 'sm' | 'md'
}) {
  return (
    <span
      className={cx(
        'num inline-flex items-center rounded-full border font-bold leading-none whitespace-nowrap',
        size === 'md' ? 'px-2 py-1 text-xs' : 'px-1.5 py-[3px] text-2xs',
      )}
      style={{ color, borderColor: withAlpha(color, 0.45), background: withAlpha(color, 0.1) }}
      title={formatPriceDeltaPrecise(dropPct, usual)}
    >
      {formatPriceDelta(dropPct)} vs usual
    </span>
  )
}

export function WarmingPill({ children, title }: { children: ReactNode; title?: string }) {
  return (
    <span
      title={title}
      className="num inline-flex items-center gap-1 whitespace-nowrap rounded-full border border-warm/40 bg-warm/10 px-1.5 py-[3px] text-2xs leading-none text-warm"
    >
      <Clock3 aria-hidden className="size-3" strokeWidth={2.25} />
      {children}
    </span>
  )
}

/** "No price" on a trip; a nation without any price passes "No price". */
export function NoDataPill({ children = 'No price' }: { children?: ReactNode }) {
  return (
    <span className="inline-flex items-center gap-1 whitespace-nowrap rounded-full border border-nodata bg-nodata/15 px-1.5 py-[3px] text-2xs leading-none text-ink-3">
      <CircleSlash aria-hidden className="size-3" strokeWidth={2.25} />
      {children}
    </span>
  )
}

/** Neutral outlined tag (source, gateway, stale...). */
export function Tag({ children, title, tone = 'neutral' }: { children: ReactNode; title?: string; tone?: 'neutral' | 'caution' | 'select' }) {
  const tones = {
    neutral: 'border-line-strong text-ink-2',
    caution: 'border-caution/50 text-caution',
    select: 'border-select/60 text-select',
  }
  return (
    <span
      title={title}
      className={cx('inline-flex items-center gap-1 whitespace-nowrap rounded-[3px] border px-1 py-px text-2xs leading-tight', tones[tone])}
    >
      {children}
    </span>
  )
}

/** The STALE tag of a live dashboard whose newest counting scrape started more than 3 x cadence_hours ago (§10.4). */
export function StaleTag({ cadenceHours, children }: { cadenceHours: number; children?: ReactNode }) {
  return (
    <Tag tone="caution" title={staleTitle(cadenceHours)}>
      STALE
      {children}
    </Tag>
  )
}

export function HealthIcon({ status, className = 'size-3.5' }: { status: HealthStatus; className?: string }) {
  const Icon = status === 'HEALTHY' ? CheckCircle2 : status === 'DEGRADED' ? AlertTriangle : AlertOctagon
  return <Icon aria-hidden className={className} style={{ color: HEALTH_COLOR[status] }} strokeWidth={2.25} />
}

/** Health status always pairs color with an icon and the word. */
export function HealthBadge({ status, size = 'sm' }: { status: HealthStatus; size?: 'sm' | 'md' }) {
  return (
    <span
      className={cx('inline-flex items-center gap-1 font-bold', size === 'md' ? 'text-sm' : 'text-2xs')}
      style={{ color: HEALTH_COLOR[status] }}
    >
      <HealthIcon status={status} className={size === 'md' ? 'size-4' : 'size-3.5'} />
      {HEALTH_LABEL[status]}
    </span>
  )
}

export function ProviderStatusBadge({ status }: { status: ProviderStatus }) {
  const tone = PROVIDER_TONE[status]
  if (tone === 'NEUTRAL') {
    return (
      <span className="inline-flex items-center gap-1 text-2xs font-bold text-ink-2">
        <CircleSlash aria-hidden className="size-3.5" strokeWidth={2.25} />
        {PROVIDER_LABEL[status]}
      </span>
    )
  }
  return (
    <span className="inline-flex items-center gap-1 text-2xs font-bold" style={{ color: HEALTH_COLOR[tone] }}>
      <HealthIcon status={tone} />
      {PROVIDER_LABEL[status]}
    </span>
  )
}
