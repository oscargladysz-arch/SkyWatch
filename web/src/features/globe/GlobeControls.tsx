import { RotateCw } from 'lucide-react'
import type { OriginCode } from '../../types/bundles'
import { GRADIENT_STOPS, NO_DATA_COLOR, WARMING_COLOR } from '../../lib/colors'
import type { ColorMode } from '../../lib/deals'
import { MINUS } from '../../lib/format'
import type { OriginFilter } from '../../lib/globeData'
import { cx } from '../../lib/status'

/** Single-choice segmented control built on native radio inputs (arrow keys work natively). */
function RadioGroup<T extends string>({
  label,
  name,
  value,
  options,
  onChange,
  size = 'sm',
}: {
  label: string
  name: string
  value: T
  options: ReadonlyArray<{ value: T; label: string; title?: string }>
  onChange: (v: T) => void
  size?: 'sm' | 'xs'
}) {
  return (
    <fieldset className="inline-flex min-w-0 flex-wrap gap-1">
      <legend className="sr-only">{label}</legend>
      {options.map((o) => {
        const checked = o.value === value
        return (
          <label
            key={o.value}
            title={o.title}
            className={cx(
              'radio-pill relative cursor-pointer rounded-full border leading-none whitespace-nowrap transition-colors',
              size === 'xs' ? 'px-2 py-1 text-2xs' : 'num px-2.5 py-1.5 text-2xs font-bold',
              checked ? 'border-select bg-select/15 text-select' : 'border-line-strong bg-obsidian/70 text-ink-2 hover:text-ink',
            )}
          >
            <input
              type="radio"
              name={name}
              value={o.value}
              checked={checked}
              onChange={() => onChange(o.value)}
              className="sr-only"
            />
            {o.label}
          </label>
        )
      })}
    </fieldset>
  )
}

export function OriginPills({
  origins,
  value,
  onChange,
}: {
  origins: readonly { iata: OriginCode; short_name: string }[]
  value: OriginFilter
  onChange: (v: OriginFilter) => void
}) {
  const options: Array<{ value: OriginFilter; label: string; title?: string }> = [
    { value: 'ALL', label: 'ALL', title: 'All six airports: best deal per city' },
    ...origins.map((o) => ({ value: o.iata as OriginFilter, label: o.iata, title: o.short_name })),
  ]
  return <RadioGroup label="Origin airport" name="origin-filter" value={value} options={options} onChange={onChange} />
}

export function ModeToggle({ value, onChange }: { value: ColorMode; onChange: (v: ColorMode) => void }) {
  return (
    <RadioGroup<ColorMode>
      label="Route coloring"
      name="color-mode"
      size="xs"
      value={value}
      onChange={onChange}
      options={[
        { value: 'strict', label: 'Historical Deals (Strict)', title: 'Only routes with 7+ days of history are scored; warming routes stay muted' },
        { value: 'preview', label: 'Warmup Preview', title: 'Warming routes colored by their provisional value score' },
      ]}
    />
  )
}

export function AutoRotateSwitch({ checked, onChange, disabled }: { checked: boolean; onChange: (v: boolean) => void; disabled?: boolean }) {
  return (
    <button
      type="button"
      role="switch"
      aria-checked={checked}
      disabled={disabled}
      onClick={() => onChange(!checked)}
      title={disabled ? 'Auto-rotate is off while reduced motion is requested' : undefined}
      className={cx(
        'inline-flex items-center gap-1.5 rounded-full border px-2 py-1 text-2xs whitespace-nowrap disabled:opacity-50',
        checked ? 'border-select/70 text-select' : 'border-line-strong text-ink-2 hover:text-ink',
      )}
    >
      <RotateCw aria-hidden className="size-3" />
      Auto-rotate
      <span aria-hidden className={cx('relative h-3 w-5 rounded-full transition-colors', checked ? 'bg-select/70' : 'bg-line-strong')}>
        <span className={cx('absolute top-0.5 size-2 rounded-full bg-ink transition-[left]', checked ? 'left-2.5' : 'left-0.5')} />
      </span>
    </button>
  )
}

export function DealSlider({ value, onChange }: { value: number; onChange: (v: number) => void }) {
  const text = value === 0 ? 'All flights' : `Deals ≥ ${value}% below median`
  return (
    <label className="flex min-w-0 items-center gap-2 text-2xs text-ink-2">
      <span className="shrink-0">Deal filter</span>
      <input
        type="range"
        min={0}
        max={40}
        step={5}
        value={value}
        onChange={(e) => onChange(Number(e.target.value))}
        aria-valuetext={text}
        className="w-28 min-w-0"
      />
      <span className="num w-[9.5rem] shrink-0 text-ink">{text}</span>
    </label>
  )
}

// Price delta d (−40..+40) maps to deal_score s = 50 − 1.25·d, so x% = 100 − s.
const LEGEND_GRADIENT = `linear-gradient(to right, ${[...GRADIENT_STOPS]
  .reverse()
  .map(([s, c]) => `${c} ${(100 - s).toFixed(3)}%`)
  .join(', ')})`
const TIER_TICKS = [12.5, 31.25, 43.75, 56.25, 75] // drop 30 / 15 / 5 / −5 / −20

export function ColorLegend({ mode }: { mode: ColorMode }) {
  return (
    <figure className="min-w-0" aria-label="Color scale: price versus each route's own prior median">
      <div className="relative h-2 w-64 max-w-full rounded-full" style={{ background: LEGEND_GRADIENT }}>
        {TIER_TICKS.map((x) => (
          <span key={x} aria-hidden className="absolute -top-0.5 h-3 w-px bg-obsidian/80" style={{ left: `${x}%` }} />
        ))}
      </div>
      <figcaption className="num mt-1 flex w-64 max-w-full justify-between gap-2 text-2xs whitespace-nowrap text-ink-2">
        <span>{MINUS}40% Steal</span>
        <span>0% Median</span>
        <span>+40% Overpriced</span>
      </figcaption>
      <div className="mt-1.5 flex flex-wrap items-center gap-x-3 gap-y-1 text-2xs text-ink-2">
        <span className="inline-flex items-center gap-1.5">
          <span aria-hidden className="h-0.5 w-3 rounded" style={{ background: WARMING_COLOR, opacity: mode === 'strict' ? 0.7 : 1 }} />
          {mode === 'strict' ? 'Warming up' : 'Warming up: provisional value'}
        </span>
        <span className="inline-flex items-center gap-1.5">
          <span aria-hidden className="size-1.5 rounded-full" style={{ background: NO_DATA_COLOR }} />
          No data
        </span>
      </div>
    </figure>
  )
}
