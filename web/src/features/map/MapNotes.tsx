/** The notes beside the map: the best deals, what the colors mean and the deal filter (ARCHITECTURE.md §10.5). */
import { type CSSProperties, useId } from 'react'
import type { GlobeArc } from '../../types/bundles'
import { Choice, Verdict } from '../../components/ui'
import { GRADIENT_STOPS, WARMING_COLOR } from '../../lib/colors'
import type { ColorMode } from '../../lib/deals'
import { formatAge, formatDates, formatUsd, plural } from '../../lib/format'

export interface BestDealsProps {
  deals: readonly GlobeArc[]
  /** Why the list is empty: no trip has a deal score, none of the shown trip type has one, or the slider hides them. */
  empty: 'no-scores' | 'no-scores-of-type' | 'slider'
  tripLabel: string | null
  requiredDays: number
  minDrop: number
  nowMs: number
  onShowAllPrices: () => void
}

export function BestDeals({ deals, empty, tripLabel, requiredDays, minDrop, nowMs, onShowAllPrices }: BestDealsProps) {
  const id = useId()
  const ofType = tripLabel === null ? 'No trip' : `No trip of the type "${tripLabel}"`
  const howLong = `A trip gets one once SkyWatch has its price from ${plural(requiredDays, 'earlier day')}.`
  return (
    <section aria-labelledby={id} className="note-deals flex flex-col gap-1">
      <h2 id={id} className="text-lg font-bold">
        Best deals
      </h2>
      {deals.length > 0 ? (
        <ol>
          {deals.map((a) => (
            <li key={a.key}>
              <a
                href={`#nation/${a.iso2}/${a.city}`}
                title={`${a.city_name}, ${a.nation}: ${a.label}, checked ${formatAge(a.observed_at, nowMs)}`}
                className="flex flex-col gap-0.75 border-b border-line py-1.75 -outline-offset-3 hover:bg-foam"
              >
                <span className="flex items-baseline justify-between gap-2 font-bold">
                  <span className="min-w-0 truncate">{a.city_name}</span>
                  <span>{formatUsd(a.price_usd)}</span>
                </span>
                <span className="flex items-center justify-between gap-2">
                  <span className="min-w-0 text-xs text-ink-2">{`${formatDates(a.depart_date, a.return_date)}, ${a.origin}`}</span>
                  <Verdict trip={a} requiredDays={requiredDays} />
                </span>
              </a>
            </li>
          ))}
        </ol>
      ) : empty === 'slider' ? (
        <>
          <p>{`${ofType} is at least ${minDrop}% below its usual price.`}</p>
          <button type="button" onClick={onShowAllPrices} className="btn btn-sm mt-1 self-start">
            Show all prices
          </button>
        </>
      ) : (
        <p>{empty === 'no-scores' ? `No deal scores yet. ${howLong}` : `${ofType} has a deal score yet. ${howLong}`}</p>
      )}
    </section>
  )
}

// The bar runs from score 100 on the left to score 0 on the right, so x% = 100 − score.
const KEY_GRADIENT = `linear-gradient(to right, ${[...GRADIENT_STOPS]
  .reverse()
  .map(([s, c]) => `${c} ${(100 - s).toFixed(3)}%`)
  .join(', ')})`
// The drop thresholds of the tiers (§7.4), from STEAL down to OVERPRICED.
const TIER_DROPS = [30, 15, 5, -5, -20]

const MODES: ReadonlyArray<{ value: ColorMode; label: string; title: string }> = [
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
]

/** A mark as the map draws it, on a piece of its water. */
function KeyMark({ kind, children }: { kind: 'warming' | 'no-price' | 'too-far'; children: string }) {
  return (
    <span className="flex items-center gap-1.5">
      <svg aria-hidden width="14" height="12" viewBox="0 0 14 12">
        <rect width="14" height="12" rx="2" className="fill-far" />
        {kind === 'warming' && <rect y="5" width="14" height="2" fill={WARMING_COLOR} />}
        {kind === 'no-price' && <circle cx="7" cy="6" r="3" fill="none" stroke="#B9CBD6" strokeWidth="1.25" />}
        {kind === 'too-far' && <circle cx="7" cy="6" r="1.75" fill="none" stroke="#fff" strokeOpacity="0.7" />}
      </svg>
      {children}
    </span>
  )
}

export function ColorKey({ mode, clampPct, onChange }: { mode: ColorMode; clampPct: number; onChange: (mode: ColorMode) => void }) {
  const id = useId()
  const deal = mode === 'deal'
  // deal_score = 50 + drop × 50 / clamp, so a drop d sits at x% = 50 − d × 50 / clamp.
  const marks = deal ? TIER_DROPS.map((d) => Math.min(100, Math.max(0, 50 - (d * 50) / clampPct))) : []
  const ends = deal ? [`${clampPct}% below usual`, 'Usual', `${clampPct}% above`] : ['Score 100', 'Score 50', 'Score 0']
  return (
    <section aria-labelledby={id} className="note-key flex flex-col gap-2">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h2 id={id} className="font-bold">
          Color shows
        </h2>
        <Choice label="Color shows" value={mode} options={MODES} onChange={onChange} />
      </div>
      <div aria-hidden className="relative h-5.5">
        <div className="absolute inset-x-0 inset-y-1 rounded-[3px]" style={{ background: KEY_GRADIENT }} />
        {marks.map((x) => (
          <span key={x} className="absolute inset-y-0 w-[1.5px] bg-ink" style={{ left: `${x}%` }} />
        ))}
      </div>
      <div className="flex justify-between gap-2 text-xs whitespace-nowrap">
        {ends.map((e) => (
          <span key={e}>{e}</span>
        ))}
      </div>
      <div className="flex flex-wrap gap-x-4 gap-y-1 text-xs">
        {deal && <KeyMark kind="warming">Warming up</KeyMark>}
        <KeyMark kind="no-price">No price</KeyMark>
        <KeyMark kind="too-far">Too far</KeyMark>
      </div>
    </section>
  )
}

const MAX_DROP = 40
const STEP = 5

export function DealFilter({ value, onChange }: { value: number; onChange: (v: number) => void }) {
  const id = useId()
  const text = value === 0 ? 'All prices' : `Deals at least ${value}% below usual`
  return (
    <div className="note-filter flex flex-col">
      <div className="flex flex-wrap items-baseline justify-between gap-x-2">
        <label htmlFor={id} className="font-bold">
          Deal filter
        </label>
        <span className="text-xs">{text}</span>
      </div>
      <input
        id={id}
        type="range"
        min={0}
        max={MAX_DROP}
        step={STEP}
        value={value}
        onChange={(e) => onChange(Number(e.target.value))}
        aria-valuetext={text}
        className="slider"
        // The thumb is 18 px wide, so its middle runs from 9 px to 9 px before the end.
        style={{ '--fill': `calc(9px + (100% - 18px) * ${value / MAX_DROP})` } as CSSProperties}
      />
      <svg aria-hidden className="h-1 w-full px-2.25" preserveAspectRatio="none" viewBox="0 0 80 4">
        <path d={Array.from({ length: MAX_DROP / STEP + 1 }, (_, i) => `M${i * 10} 0V4`).join('')} className="stroke-ink-2" vectorEffect="non-scaling-stroke" />
      </svg>
    </div>
  )
}
