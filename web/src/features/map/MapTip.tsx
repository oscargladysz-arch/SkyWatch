/** The tooltip of the range map and of the globe: it stands beside the pointer and stays inside the map. */
import { type ReactNode, type RefObject, useLayoutEffect, useRef } from 'react'
import type { GlobePoint, OriginInfo, TripRef } from '../../types/bundles'
import { Meter, Verdict } from '../../components/ui'
import { TIER_LABELS } from '../../lib/colors'
import { type ColorMode, tripColor, warmupDays, warmupText } from '../../lib/deals'
import { formatAge, formatTrip, formatUsd, numberWord, roundAway } from '../../lib/format'
import { homeAirportsText, maxStopsText } from '../../lib/tripText'

/** Where the pointer is on the page. */
export interface PointerSpot {
  x: number
  y: number
}

const GAP = 14

/** Follows the pointer without a render per move: `pointer` holds its newest place, `frame` is the map. */
export function MapTip({ frame, pointer, children }: { frame: RefObject<HTMLElement | null>; pointer: RefObject<PointerSpot>; children: ReactNode }) {
  const ref = useRef<HTMLDivElement>(null)
  useLayoutEffect(() => {
    const map = frame.current
    const tip = ref.current
    if (!map || !tip) return
    const place = () => {
      const box = map.getBoundingClientRect()
      const [x, y] = [pointer.current.x - box.left, pointer.current.y - box.top]
      const left = x + GAP + tip.offsetWidth <= box.width ? x + GAP : x - GAP - tip.offsetWidth
      const top = y + GAP + tip.offsetHeight <= box.height ? y + GAP : y - GAP - tip.offsetHeight
      tip.style.left = `${Math.max(0, left)}px`
      tip.style.top = `${Math.max(0, top)}px`
    }
    place()
    map.addEventListener('pointermove', place)
    return () => map.removeEventListener('pointermove', place)
  })
  return (
    <div
      ref={ref}
      role="tooltip"
      className="pointer-events-none absolute z-20 flex w-60 max-w-full flex-col gap-0.5 rounded-md border border-ink bg-hull px-3 py-2.5 text-xs"
    >
      {children}
    </div>
  )
}

const Heading = ({ children }: { children: string }) => <span className="text-sm font-bold">{children}</span>

/** Home: what the middle of the map is and what every price means. */
export function HomeTip({ origins }: { origins: readonly OriginInfo[] }) {
  const codes = origins.map((o) => o.iata).join(', ')
  return (
    <>
      <Heading>Home</Heading>
      <span>{`The middle of your ${homeAirportsText(origins.length)} (${codes}). Every price is the cheapest of the ${numberWord(origins.length)}.`}</span>
    </>
  )
}

function TripVerdict({ trip, mode, requiredDays }: { trip: TripRef; mode: ColorMode; requiredDays: number }) {
  const { provisional_value_score: preview, tier } = trip.scores
  if (mode === 'preview' && preview !== null) {
    return (
      <span className="flex min-h-5.5 items-center gap-2">
        <span aria-hidden className="size-3 rounded-[3px]" style={{ backgroundColor: tripColor(trip, 'preview') }} />
        {`Preview score ${roundAway(preview)}`}
      </span>
    )
  }
  if (trip.status === 'VERIFIED') {
    return (
      <span className="flex items-center gap-2 py-0.5">
        <Verdict trip={trip} requiredDays={requiredDays} />
        {tier !== null && <span>{TIER_LABELS[tier]}</span>}
      </span>
    )
  }
  return (
    <span className="flex min-h-5.5 items-center gap-1.5">
      {warmupText(trip.sample_days, requiredDays)}
      <Meter done={warmupDays(trip.sample_days, requiredDays).done} required={requiredDays} />
    </span>
  )
}

/** A city: the trip it stands for, "No price", or the trip type it is too far for. */
export function CityTip({
  point,
  trip,
  tooFarFor,
  mode,
  requiredDays,
  nowMs,
}: {
  point: GlobePoint
  trip: TripRef | null
  /** The chosen trip type when this city is beyond its reach. */
  tooFarFor: string | null
  mode: ColorMode
  requiredDays: number
  nowMs: number
}) {
  return (
    <>
      <Heading>{`${point.city_name}, ${point.nation}`}</Heading>
      {tooFarFor !== null ? (
        <span>{`Not looked for. Too far for: ${tooFarFor}`}</span>
      ) : trip === null ? (
        <span>No price</span>
      ) : (
        <>
          <span>
            {trip.label}, <b>{formatUsd(trip.price_usd)}</b>
          </span>
          <span className="text-ink-2">{formatTrip(trip.depart_date, trip.return_date, trip.days)}</span>
          <TripVerdict trip={trip} mode={mode} requiredDays={requiredDays} />
          <span className="text-ink-2">{`Checked ${formatAge(trip.observed_at, nowMs)}, from ${trip.origin}, ${maxStopsText(trip.stops)}`}</span>
        </>
      )}
    </>
  )
}
