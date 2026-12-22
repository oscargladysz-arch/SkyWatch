import { RotateCw } from 'lucide-react'
import { useId } from 'react'
import type { TripType } from '../../types/bundles'
import { GRADIENT_STOPS, NO_DATA_COLOR, WARMING_COLOR } from '../../lib/colors'
import type { ColorMode } from '../../lib/deals'
import type { TripFilter } from '../../lib/globeData'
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
              size === 'xs' ? 'px-2 py-1 text-2xs' : 'px-2.5 py-1.5 text-2xs font-bold',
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

/** "All trips" plus one pill per trip type with an active slot, labelled from the bundle (§10.5). */
export function TripTypePills({
  tripTypes,
  value,
  onChange,
}: {
  tripTypes: readonly { trip: TripType; label: string }[]
  value: TripFilter
  onChange: (v: TripFilter) => void
}) {
  const options: Array<{ value: TripFilter; label: string }> = [
    { value: 'all', label: 'All trips' },
    ...tripTypes.map((t) => ({ value: t.trip, label: t.label })),
  ]
  return <RadioGroup<TripFilter> label="Trip type" name="trip-filter" value={value} options={options} onChange={onChange} />
}

export function ModeToggle({ value, onChange }: { value: ColorMode; onChange: (v: ColorMode) => void }) {
  return (
    <RadioGroup<ColorMode>
      label="Color by"
      name="color-mode"
      size="xs"
      value={value}
      onChange={onChange}
      options={[
        {
          value: 'deal',
          label: 'Deal score',
          title: 'Colors each trip that has a deal score by its price against its usual price. Trips that are still warming up are cyan.',
        },
        {
          value: 'preview',
          label: 'Preview score',
          title: 'Colors every trip with a price by its preview score, which compares its price per kilometre with similar trips.',
        },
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
  const text = value === 0 ? 'All prices' : `Deals at least ${value}% below usual`
  return (
    <label className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1 text-2xs text-ink-2">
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
      <span className="text-ink sm:min-w-[11.5rem] sm:shrink-0">{text}</span>
    </label>
  )
}

// The bar runs from score 100 on the left to score 0 on the right, so x% = 100 − score.
const LEGEND_GRADIENT = `linear-gradient(to right, ${[...GRADIENT_STOPS]
  .reverse()
  .map(([s, c]) => `${c} ${(100 - s).toFixed(3)}%`)
  .join(', ')})`
// The drop thresholds of the tiers (§7.4), from STEAL down to OVERPRICED.
const TIER_DROPS = [30, 15, 5, -5, -20]

export function ColorLegend({ mode, clampPct }: { mode: ColorMode; clampPct: number }) {
  const deal = mode === 'deal'
  const caption = deal
    ? "Color: the price against the trip's usual price"
    : 'Color: the preview score, the price per kilometre against similar trips'
  // deal_score = 50 + drop × 50 / clamp, so a drop d sits at x% = 50 − d × 50 / clamp.
  const ticks = deal ? TIER_DROPS.map((d) => Math.min(100, Math.max(0, 50 - (d * 50) / clampPct))) : []
  const ends = deal ? [`${clampPct}% below usual`, 'Usual', `${clampPct}% above usual`] : ['Score 100', 'Score 50', 'Score 0']
  const captionId = useId()
  return (
    <figure aria-labelledby={captionId} className="w-64 max-w-full min-w-0">
      <figcaption id={captionId} className="mb-1.5 text-2xs text-ink-2">
        {caption}
      </figcaption>
      <div aria-hidden className="relative h-2 w-full rounded-full" style={{ background: LEGEND_GRADIENT }}>
        {ticks.map((x) => (
          <span key={x} className="absolute -top-0.5 h-3 w-px bg-obsidian/80" style={{ left: `${x}%` }} />
        ))}
      </div>
      <div className="num mt-1 flex justify-between gap-2 text-2xs whitespace-nowrap text-ink-2">
        {ends.map((e) => (
          <span key={e}>{e}</span>
        ))}
      </div>
      <div className="mt-1.5 flex flex-wrap items-center gap-x-3 gap-y-1 text-2xs text-ink-2">
        {deal && (
          <span className="inline-flex items-center gap-1.5">
            <span aria-hidden className="h-0.5 w-3 rounded" style={{ background: WARMING_COLOR }} />
            Warming up
          </span>
        )}
        <span className="inline-flex items-center gap-1.5">
          <span aria-hidden className="size-1.5 rounded-full" style={{ background: NO_DATA_COLOR }} />
          No price
        </span>
      </div>
    </figure>
  )
}
