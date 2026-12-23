/** The trip type of the whole view: the nation list and the map show the same trips (ARCHITECTURE.md §10.3). */
import { useId } from 'react'
import type { GlobePoint, TripType, TripTypeInfo } from '../../types/bundles'
import { formatMinutes, plural } from '../../lib/format'
import type { TripFilter } from '../../lib/globeData'
import { cx } from '../../lib/status'

const WATER: Readonly<Record<TripType, string>> = { long_weekend: 'bg-near', break_8: 'bg-mid', break_11: 'bg-far' }

interface TripTypeBarProps {
  value: TripFilter
  /** The trip types with an active slot. */
  tripTypes: readonly TripTypeInfo[]
  points: readonly GlobePoint[]
  onChange: (trip: TripFilter) => void
}

export function TripTypeBar({ value, tripTypes, points, onChange }: TripTypeBarProps) {
  const name = useId()
  const choices: Array<{ trip: TripFilter; label: string; reach: string | null; text: string }> = [
    { trip: 'all', label: 'All trips', reach: null, text: 'the best trip per city' },
    ...tripTypes.map((t) => ({
      trip: t.trip,
      label: t.label,
      reach: t.max_travel_minutes === null ? null : `${formatMinutes(t.max_travel_minutes)}, `,
      text: plural(points.filter((p) => p.eligible.includes(t.trip)).length, 'city', 'cities'),
    })),
  ]
  return (
    <fieldset className="grid shrink-0 grid-cols-2 gap-1 sm:grid-flow-col sm:auto-cols-fr sm:grid-cols-none">
      <legend className="sr-only">Trip type</legend>
      {choices.map(({ trip, label, reach, text }) => {
        const water = trip === 'all' ? 'bg-hull' : cx(WATER[trip], 'text-white')
        return (
          <label
            key={trip}
            className={cx(
              'choice relative flex min-h-13 items-center gap-2.5 rounded-md border-3 px-2 lg:px-3.5',
              water,
              trip === value ? 'border-route' : 'border-transparent',
            )}
          >
            <input type="radio" name={name} value={trip} checked={trip === value} onChange={() => onChange(trip)} className="sr-only" />
            <svg aria-hidden viewBox="0 0 18 18" className="size-4.5 shrink-0">
              <circle cx="9" cy="9" r="7.5" fill="none" stroke="currentColor" strokeWidth="1.5" />
              {trip === value && <circle cx="9" cy="9" r="4" fill="currentColor" />}
            </svg>
            <span className="flex min-w-0 flex-col">
              <b className="truncate">{label}</b>
              <span className="text-xs">
                {reach !== null && (
                  <>
                    <span className="max-sm:sr-only">up to </span>
                    {reach}
                  </>
                )}
                {text}
              </span>
            </span>
          </label>
        )
      })}
    </fieldset>
  )
}
