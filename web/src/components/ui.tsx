/** Small shared primitives: badges, pills, status readouts. */
import { AlertOctagon, AlertTriangle, CheckCircle2, CircleSlash, Clock3 } from 'lucide-react'
import type { ReactNode } from 'react'
import type { HealthStatus, ProviderStatus } from '../types/bundles'
import { withAlpha } from '../lib/colors'
import { formatPriceDelta, formatPriceDeltaPrecise } from '../lib/format'
import { HEALTH_COLOR, PROVIDER_LABEL, PROVIDER_TONE, cx } from '../lib/status'

/** IATA airport designator (mono, outlined). */
export function OriginBadge({ code, tone = 'default', title }: { code: string; tone?: 'default' | 'strong'; title?: string }) {
  return (
    <span
      title={title}
      className={cx(
        'num inline-flex items-center rounded-[3px] border px-1 py-px text-2xs font-bold leading-none',
        tone === 'strong' ? 'border-ink-2 text-ink' : 'border-line-strong text-ink-2',
      )}
    >
      {code}
    </span>
  )
}

/** Price change vs median, colored by the route's deal color (brief: green for drops, red for rises). */
export function DeltaPill({ dropPct, color, size = 'sm' }: { dropPct: number; color: string; size?: 'sm' | 'md' }) {
  return (
    <span
      className={cx(
        'num inline-flex items-center rounded-full border font-bold leading-none whitespace-nowrap',
        size === 'md' ? 'px-2 py-1 text-xs' : 'px-1.5 py-[3px] text-2xs',
      )}
      style={{ color, borderColor: withAlpha(color, 0.45), background: withAlpha(color, 0.1) }}
      title={`${formatPriceDeltaPrecise(dropPct)} vs prior median`}
    >
      {formatPriceDelta(dropPct)}
    </span>
  )
}

export function WarmingPill({ children }: { children: ReactNode }) {
  return (
    <span className="num inline-flex items-center gap-1 whitespace-nowrap rounded-full border border-warm/40 bg-warm/10 px-1.5 py-[3px] text-2xs leading-none text-warm">
      <Clock3 aria-hidden className="size-3" strokeWidth={2.25} />
      {children}
    </span>
  )
}

export function NoDataPill({ children = 'No Data' }: { children?: ReactNode }) {
  return (
    <span className="inline-flex items-center gap-1 whitespace-nowrap rounded-full border border-nodata bg-nodata/15 px-1.5 py-[3px] text-2xs leading-none text-ink-3">
      <CircleSlash aria-hidden className="size-3" strokeWidth={2.25} />
      {children}
    </span>
  )
}

/** Neutral outlined tag (flex, source, gateway...). */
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

export function HealthIcon({ status, className = 'size-3.5' }: { status: HealthStatus; className?: string }) {
  const Icon = status === 'HEALTHY' ? CheckCircle2 : status === 'DEGRADED' ? AlertTriangle : AlertOctagon
  return <Icon aria-hidden className={className} style={{ color: HEALTH_COLOR[status] }} strokeWidth={2.25} />
}

/** Health status always pairs color with an icon and the word. */
export function HealthBadge({ status, size = 'sm' }: { status: HealthStatus; size?: 'sm' | 'md' }) {
  return (
    <span
      className={cx('num inline-flex items-center gap-1 font-bold tracking-wide', size === 'md' ? 'text-sm' : 'text-2xs')}
      style={{ color: HEALTH_COLOR[status] }}
    >
      <HealthIcon status={status} className={size === 'md' ? 'size-4' : 'size-3.5'} />
      {status}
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

/** Label-over-value readout used across the instrument panels. */
export function Readout({ label, children, sub, className }: { label: string; children: ReactNode; sub?: ReactNode; className?: string }) {
  return (
    <div className={cx('min-w-0', className)}>
      <div className="truncate text-2xs text-ink-3">{label}</div>
      <div className="num truncate text-sm text-ink">{children}</div>
      {sub !== undefined && <div className="num truncate text-2xs text-ink-3">{sub}</div>}
    </div>
  )
}
