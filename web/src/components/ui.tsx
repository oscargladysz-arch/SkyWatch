/** Small shared parts: the verdict on a price, health icons, tags, notes and controls. */
import { useId } from 'react'
import type { HealthStatus, TripRef } from '../types/bundles'
import { tripColor, warmupDays, warmupTitle } from '../lib/deals'
import { formatPriceDelta, formatPriceDeltaPrecise, formatPriceDeltaShort } from '../lib/format'
import { HEALTH_COLOR, cx } from '../lib/status'

const CHIP = 'inline-flex min-h-5.5 items-center rounded-[3px] px-1.75 text-xs whitespace-nowrap'

/** One bar per day a deal score needs; the days with a price are filled. The words beside it say the same. */
export function Meter({ done, required }: { done: number; required: number }) {
  const bars = (from: number, to: number) => Array.from({ length: to - from }, (_, i) => `M${(from + i) * 6} 0h4v10h-4z`).join('')
  return (
    <svg aria-hidden width={required * 6 - 2} height="10" className="shrink-0">
      <path d={bars(0, done)} className="fill-warm" />
      <path d={bars(done, required)} className="fill-line" />
    </svg>
  )
}

/** How a price compares: "27% below usual" on its deal color, "2 of 7 days" while it warms up, or "No price". */
export function Verdict({
  trip,
  requiredDays,
  short = false,
}: {
  trip: Pick<TripRef, 'status' | 'scores' | 'sample_days'> | null
  requiredDays: number
  /** "27% below" without the last word. */
  short?: boolean
}) {
  if (trip === null) return <span className={cx(CHIP, 'border border-line bg-hull text-ink-2')}>No price</span>
  const drop = trip.scores.drop_pct
  if (trip.status === 'VERIFIED' && drop !== null) {
    return (
      <span className={cx(CHIP, 'font-bold text-ink')} style={{ backgroundColor: tripColor(trip) }} title={formatPriceDeltaPrecise(drop)}>
        {short ? formatPriceDeltaShort(drop) : formatPriceDelta(drop)}
      </span>
    )
  }
  const { done, text } = warmupDays(trip.sample_days, requiredDays)
  return (
    <span className="inline-flex min-h-5.5 items-center gap-1.5 text-xs whitespace-nowrap text-ink-2" title={warmupTitle(requiredDays)}>
      <span>{text}</span>
      <Meter done={done} required={requiredDays} />
    </span>
  )
}

/** A circle with a check, a triangle, a square with a cross, or an empty ring for an unknown health. The word stands beside it. */
export function HealthIcon({ status, className = 'size-4.5' }: { status: HealthStatus | null; className?: string }) {
  const color = status === null ? undefined : HEALTH_COLOR[status]
  return (
    <svg aria-hidden viewBox="0 0 18 18" fill="none" strokeLinecap="round" strokeLinejoin="round" className={cx('shrink-0', className)}>
      {status === null && <circle cx="9" cy="9" r="7" strokeWidth="2" className="stroke-ink-2" />}
      {status === 'HEALTHY' && (
        <>
          <circle cx="9" cy="9" r="8" fill={color} />
          <path d="M5.5 9.2L8 11.6L12.5 6.6" strokeWidth="1.9" className="stroke-ink" />
        </>
      )}
      {status === 'DEGRADED' && (
        <>
          <path d="M9 1.5L17 16H1Z" fill={color} />
          <path d="M9 6.5V10.5M9 13V13.2" strokeWidth="1.8" className="stroke-ink" />
        </>
      )}
      {status === 'ERROR' && (
        <>
          <rect x="1.5" y="1.5" width="15" height="15" rx="2" fill={color} />
          <path d="M6 6L12 12M12 6L6 12" strokeWidth="1.9" stroke="#fff" />
        </>
      )}
    </svg>
  )
}

export function Spinner({ className = 'size-4.5' }: { className?: string }) {
  return (
    <svg aria-hidden viewBox="0 0 18 18" fill="none" strokeWidth="2" strokeLinecap="round" className={cx('shrink-0 animate-spin', className)}>
      <circle cx="9" cy="9" r="7" className="stroke-line" />
      <path d="M9 2A7 7 0 0 1 16 9" className="stroke-ink" />
    </svg>
  )
}

/** SkyWatch: the three rings of reach and one route out of the middle. */
export function BrandMark({ className }: { className?: string }) {
  return (
    <svg aria-hidden viewBox="0 0 26 26" className={cx('shrink-0', className)}>
      <circle cx="13" cy="13" r="13" className="fill-far" />
      <circle cx="13" cy="13" r="8.6" className="fill-mid" />
      <circle cx="13" cy="13" r="5" className="fill-near" />
      <path d="M13 13L21.5 5.5" stroke={HEALTH_COLOR.HEALTHY} strokeWidth="2" strokeLinecap="round" />
      <circle cx="13" cy="13" r="2" fill="#fff" />
    </svg>
  )
}

/** A plain outlined word: "Gateway", "Demo". */
export function Tag({ children, title }: { children: string; title?: string }) {
  return (
    <span title={title} className="shrink-0 rounded-[3px] border border-ink-2 px-1.5 text-xs whitespace-nowrap">
      {children}
    </span>
  )
}

/** A remark that starts with its subject in bold. */
export function Note({ lead, children, caution = false }: { lead: string; children: string; caution?: boolean }) {
  return (
    <p className={cx('rounded-md px-3 py-2 text-xs', caution ? 'bg-notice' : 'bg-foam')}>
      <b>{lead}.</b> {children}
    </p>
  )
}

/** One of a few values, side by side: native radio buttons, so the arrow keys work. */
export function Choice<T extends string>({
  label,
  value,
  options,
  onChange,
}: {
  label: string
  value: T
  options: ReadonlyArray<{ value: T; label: string; title?: string }>
  onChange: (value: T) => void
}) {
  const name = useId()
  return (
    <fieldset className="flex shrink-0 rounded-md border border-ink bg-hull">
      <legend className="sr-only">{label}</legend>
      {options.map((o) => (
        <label
          key={o.value}
          title={o.title}
          className="choice relative flex min-h-7.5 items-center px-3 text-xs whitespace-nowrap first-of-type:rounded-l-[5px] last-of-type:rounded-r-[5px] has-checked:bg-ink has-checked:font-bold has-checked:text-white"
        >
          <input type="radio" name={name} value={o.value} checked={o.value === value} onChange={() => onChange(o.value)} className="sr-only" />
          {o.label}
        </label>
      ))}
    </fieldset>
  )
}

export function Switch({ label, checked, onChange, disabled = false }: { label: string; checked: boolean; onChange: (on: boolean) => void; disabled?: boolean }) {
  return (
    <button
      type="button"
      role="switch"
      aria-checked={checked}
      disabled={disabled}
      onClick={() => onChange(!checked)}
      className="inline-flex min-h-8 items-center gap-2 text-xs whitespace-nowrap disabled:opacity-60"
    >
      {label}
      <svg aria-hidden width="32" height="18" viewBox="0 0 32 18">
        <rect width="32" height="18" rx="9" className={checked ? 'fill-ink' : 'fill-ink-2/70'} />
        <circle cx={checked ? 23 : 9} cy="9" r="6.5" fill="#fff" />
      </svg>
    </button>
  )
}
