import { AlertTriangle, MapPinned } from 'lucide-react'
import type { RefObject } from 'react'
import type { NationBundle, NationSummary, RouteRef } from '../../types/bundles'
import { DeltaPill, NoDataPill, OriginBadge, WarmingPill } from '../../components/ui'
import { routeColor, warmupText } from '../../lib/deals'
import { formatTrip, formatUsd } from '../../lib/format'
import { CityCard } from './CityCard'

const COVERAGE_COPY: Record<NationSummary['coverage'], string> = {
  LIVE: 'Live fares with verified baselines',
  WARMING_UP: 'Fares found; baselines still warming up',
  NO_DATA: 'No current fares from any home airport',
}

function BestLine({ label, route }: { label: string; route: RouteRef }) {
  return (
    <p className="flex flex-wrap items-center gap-x-2 gap-y-1 text-xs text-ink-2">
      <span className="text-ink-3">{label}</span>
      <OriginBadge code={route.origin} tone="strong" />
      <span className="text-ink">{route.city_name}</span>
      <span className="num text-sm font-bold text-ink">{formatUsd(route.price_usd)}</span>
      {route.status === 'VERIFIED' && route.drop_pct !== null && (
        <>
          <DeltaPill dropPct={route.drop_pct} color={routeColor(route)} />
          <span className="text-2xs text-ink-3">vs median</span>
        </>
      )}
      <span className="num text-2xs text-ink-3">{formatTrip(route.depart_date, route.return_date, route.nights)}</span>
    </p>
  )
}

/** Header shared by the loading state (summary data) and the full drill-down. */
export function NationHeader({
  nation,
  requiredDays,
  headingRef,
}: {
  nation: NationSummary
  requiredDays: number
  headingRef?: RefObject<HTMLHeadingElement | null>
}) {
  return (
    <header className="space-y-2.5 border-b border-line px-4 pt-3 pb-4">
      <div className="flex items-baseline gap-2.5 pr-9">
        <h2 ref={headingRef} tabIndex={-1} className="min-w-0 truncate text-[1.375rem] leading-tight font-bold text-ink outline-none">
          {nation.name}
        </h2>
        <span className="num text-xs text-ink-3">{nation.iso2}</span>
      </div>
      <p className="flex flex-wrap items-center gap-x-2.5 gap-y-1 text-xs text-ink-2">
        <span>{nation.region}</span>
        <span className="text-ink-3">·</span>
        <span>
          <span className="num text-ink">{nation.city_count}</span> monitored {nation.city_count === 1 ? 'city' : 'cities'}
        </span>
        <span className="text-ink-3">·</span>
        <span>
          <span className="num text-ink">{nation.routes_with_fares}</span>/<span className="num">{nation.routes_total}</span> routes with fares
        </span>
        {nation.coverage === 'WARMING_UP' && <WarmingPill>{warmupText(nation.warmup_days, requiredDays)}</WarmingPill>}
        {nation.coverage === 'NO_DATA' && <NoDataPill />}
      </p>
      <p className="sr-only">{COVERAGE_COPY[nation.coverage]}</p>
      {nation.best_deal ? (
        <BestLine label="Best deal" route={nation.best_deal} />
      ) : nation.cheapest ? (
        <BestLine label="Cheapest" route={nation.cheapest} />
      ) : (
        <p className="text-xs text-ink-3">No current fares from any of the six home airports.</p>
      )}
      {nation.is_gateway && nation.gateway_note && (
        <p className="flex items-start gap-2 rounded border border-line bg-obsidian/60 px-2.5 py-2 text-xs text-ink-2">
          <MapPinned aria-hidden className="mt-px size-4 shrink-0 text-ink-3" />
          <span>
            <span className="font-bold text-ink">No airport.</span> {nation.gateway_note}
          </span>
        </p>
      )}
      {nation.restricted && (
        <p className="flex items-start gap-2 rounded border border-caution/40 bg-caution/[0.06] px-2.5 py-2 text-xs text-ink-2">
          <AlertTriangle aria-hidden className="mt-px size-4 shrink-0 text-caution" />
          <span>
            <span className="font-bold text-caution">Restricted.</span>{' '}
            {nation.restriction_note ?? 'Travel to this nation is restricted.'} Still monitored for completeness.
          </span>
        </p>
      )}
    </header>
  )
}

interface NationDetailProps {
  bundle: NationBundle
  originNames: Readonly<Record<string, string>>
  requiredDays: number
  focusedCity: string | null
  onToggleCity: (code: string) => void
  headingRef?: RefObject<HTMLHeadingElement | null>
}

/** Full drill-down: header + every monitored city with its 6-airport snapshot. */
export function NationDetail({ bundle, originNames, requiredDays, focusedCity, onToggleCity, headingRef }: NationDetailProps) {
  return (
    <div className="nation-container" data-testid={`nation-detail-${bundle.nation.iso2}`}>
      <NationHeader nation={bundle.nation} requiredDays={requiredDays} headingRef={headingRef} />
      <ol aria-label={`Monitored cities in ${bundle.nation.name}`} className="space-y-3 px-3 py-3">
        {bundle.cities.map((c) => (
          <li key={c.code}>
            <CityCard
              city={c}
              originNames={originNames}
              requiredDays={requiredDays}
              focused={focusedCity === c.code}
              onToggleFocus={onToggleCity}
            />
          </li>
        ))}
      </ol>
    </div>
  )
}
