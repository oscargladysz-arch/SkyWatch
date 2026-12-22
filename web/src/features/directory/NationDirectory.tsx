import { AlertTriangle, MapPinned, Search, X } from 'lucide-react'
import { type KeyboardEvent, type RefObject, memo, useCallback, useMemo, useRef, useState } from 'react'
import type { GlobeArc, GlobePoint, NationSummary, TripRef, TripType } from '../../types/bundles'
import { DeltaPill, NoDataPill, WarmingPill } from '../../components/ui'
import {
  DEFAULT_QUERY,
  type DirectoryQuery,
  SORT_KEYS,
  STATUS_FILTERS,
  type SortKey,
  type StatusFilter,
  buildSearchIndex,
  directoryRows,
  eligibleTripsByNation,
  regionsOf,
  tripsByNation,
} from '../../lib/directory'
import { tripColor, warmupText, warmupTitle } from '../../lib/deals'
import { formatAge, formatAgeShort, formatUsd, roundAway } from '../../lib/format'
import { useNow } from '../../lib/hooks'
import { cx } from '../../lib/status'

/** The ages of the prices count from a clock that ticks once a minute. */
const CLOCK_MS = 60_000

interface NationDirectoryProps {
  nations: readonly NationSummary[]
  points: readonly GlobePoint[]
  arcs: readonly GlobeArc[]
  /** The trip types with an active slot, labelled from the bundle: the choices of the "Trip type" filter. */
  tripTypes: readonly { trip: TripType; label: string }[]
  requiredDays: number
  query: DirectoryQuery
  onQueryChange: (q: DirectoryQuery) => void
  selectedIso: string | null
  searchRef?: RefObject<HTMLInputElement | null>
}

/** "26% below usual", "12% above usual", or "warming up 2/3 days". */
function verdictText(t: TripRef, requiredDays: number): string {
  const drop = t.scores.drop_pct
  if (t.status === 'VERIFIED' && drop !== null) {
    const pct = roundAway(Math.abs(drop))
    if (pct === 0) return 'at the usual price'
    return `${pct}% ${drop > 0 ? 'below' : 'above'} usual`
  }
  const text = warmupText(t.sample_days, requiredDays)
  return text.charAt(0).toLowerCase() + text.slice(1)
}

/** "{Nation}, {City}: {label}, ${price}, 26% below usual, checked 3 days ago" or "{Nation}, {City}: no price" (§10.6). */
function rowLabel(n: NationSummary, trip: TripRef | null, city: string | null, requiredDays: number, age: string): string {
  const who = city ? `${n.name}, ${city}` : n.name
  if (!trip) return `${who}: no price`
  return `${who}: ${trip.label}, ${formatUsd(trip.price_usd)}, ${verdictText(trip, requiredDays)}, checked ${age}`
}

function TripPill({ trip, requiredDays }: { trip: TripRef | null; requiredDays: number }) {
  if (!trip) return <NoDataPill>No price</NoDataPill>
  if (trip.status === 'VERIFIED' && trip.scores.drop_pct !== null) {
    return <DeltaPill dropPct={trip.scores.drop_pct} color={tripColor(trip, 'deal')} />
  }
  return <WarmingPill title={warmupTitle(requiredDays)}>{warmupText(trip.sample_days, requiredDays)}</WarmingPill>
}

const NationRow = memo(function NationRow({
  nation: n,
  trip,
  onlyCity,
  selected,
  tabbable,
  requiredDays,
  age,
  ageShort,
  registerRef,
  onRowFocus,
  onRowKeyDown,
}: {
  nation: NationSummary
  /** The trip the row shows under the current trip filter. */
  trip: TripRef | null
  /** The name of the nation's city when it has exactly one. */
  onlyCity: string | null
  selected: boolean
  tabbable: boolean
  requiredDays: number
  /** The age of the trip's price, "3 days ago" and "3d ago": texts, so a tick of the clock re-renders only the rows that change. */
  age: string
  ageShort: string
  registerRef: (iso2: string, el: HTMLAnchorElement | null) => void
  onRowFocus: (iso2: string) => void
  onRowKeyDown: (e: KeyboardEvent<HTMLAnchorElement>, iso2: string) => void
}) {
  return (
    <li className="cv-auto" data-testid={`nation-row-${n.iso2}`} data-iso2={n.iso2}>
      <a
        ref={(el) => registerRef(n.iso2, el)}
        href={`#nation/${n.iso2}`}
        tabIndex={tabbable ? 0 : -1}
        aria-current={selected ? 'true' : undefined}
        aria-label={rowLabel(n, trip, trip?.city_name ?? onlyCity, requiredDays, age)}
        onFocus={() => onRowFocus(n.iso2)}
        onKeyDown={(e) => onRowKeyDown(e, n.iso2)}
        className={cx(
          'relative block border-b border-line/70 py-2 pr-3 pl-4 outline-offset-[-2px] hover:bg-raised',
          selected && 'bg-raised',
        )}
      >
        {selected && <span aria-hidden className="absolute inset-y-1 left-0 w-[3px] rounded-r bg-select" />}
        <span className="flex items-center gap-2">
          <span className={cx('min-w-0 flex-1 truncate font-bold', selected ? 'text-ink' : 'text-ink/95')}>{n.name}</span>
          <span className="num text-2xs text-ink-3">{n.iso2}</span>
          {n.restricted && (
            <span aria-hidden className="shrink-0" title={n.restriction_note ?? 'Restricted'}>
              <AlertTriangle className="size-3.5 text-caution" strokeWidth={2.25} />
            </span>
          )}
          <TripPill trip={trip} requiredDays={requiredDays} />
        </span>
        <span className="mt-1 flex items-center gap-3 text-2xs text-ink-2">
          {onlyCity && <span className="max-w-[7rem] shrink-0 truncate">{onlyCity}</span>}
          <span className="min-w-0 flex-1 truncate text-ink-3">{trip?.label}</span>
          {trip && (
            <span className="shrink-0 text-ink-3" title={`Checked ${age}`}>
              {ageShort}
            </span>
          )}
          {trip && <span className="num shrink-0 text-xs text-ink">{formatUsd(trip.price_usd)}</span>}
          {n.is_gateway && (
            <span className="inline-flex shrink-0 items-center gap-1 text-ink-3" title={n.gateway_note ?? undefined}>
              <MapPinned aria-hidden className="size-3" /> gateway
            </span>
          )}
        </span>
      </a>
    </li>
  )
})

function Select<T extends string>({
  label,
  value,
  options,
  onChange,
}: {
  label: string
  value: T
  options: ReadonlyArray<{ value: T; label: string }>
  onChange: (v: T) => void
}) {
  return (
    <label className="flex min-w-0 flex-col gap-1">
      <span className="text-2xs text-ink-3">{label}</span>
      <select
        value={value}
        onChange={(e) => onChange(e.target.value as T)}
        className="h-8 min-w-0 rounded border border-line bg-obsidian px-2 text-xs text-ink hover:border-line-strong"
      >
        {options.map((o) => (
          <option key={o.value} value={o.value}>
            {o.label}
          </option>
        ))}
      </select>
    </label>
  )
}

export function NationDirectory({ nations, points, arcs, tripTypes, requiredDays, query, onQueryChange, selectedIso, searchRef }: NationDirectoryProps) {
  const index = useMemo(() => buildSearchIndex(nations, points), [nations, points])
  const trips = useMemo(() => tripsByNation(arcs), [arcs])
  const eligibility = useMemo(() => eligibleTripsByNation(points), [points])
  const cityNames = useMemo(() => new Map(points.map((p) => [p.city, p.city_name])), [points])
  const regions = useMemo(() => regionsOf(nations), [nations])
  // A trip type whose last slot closed while the page was open counts as "All trip types", as on the globe.
  const trip = query.trip !== 'all' && tripTypes.some((t) => t.trip === query.trip) ? query.trip : 'all'
  const rows = useMemo(() => directoryRows(nations, trips, { ...query, trip }, index, eligibility), [nations, trips, query, trip, index, eligibility])
  const nowMs = useNow(CLOCK_MS)
  const [focusIso, setFocusIso] = useState<string | null>(null)
  const refs = useRef(new Map<string, HTMLAnchorElement>())

  const registerRef = useCallback((iso2: string, el: HTMLAnchorElement | null) => {
    if (el) refs.current.set(iso2, el)
    else refs.current.delete(iso2)
  }, [])

  // Roving tabindex: one row is in the tab order (focused, else selected, else first visible).
  const tabbableIso =
    (focusIso && rows.some((r) => r.nation.iso2 === focusIso) && focusIso) ||
    (selectedIso && rows.some((r) => r.nation.iso2 === selectedIso) && selectedIso) ||
    rows[0]?.nation.iso2 ||
    null

  const moveFocus = useCallback(
    (to: number) => {
      const target = rows[Math.max(0, Math.min(rows.length - 1, to))]?.nation
      if (!target) return
      setFocusIso(target.iso2)
      refs.current.get(target.iso2)?.focus()
    },
    [rows],
  )

  // Arrow keys / Home / End / PageUp / PageDown move through the list (roving tabindex).
  const onRowKeyDown = useCallback(
    (e: KeyboardEvent<HTMLAnchorElement>, iso2: string) => {
      const current = rows.findIndex((r) => r.nation.iso2 === iso2)
      const keys: Record<string, number> = {
        ArrowDown: current + 1,
        ArrowUp: current - 1,
        Home: 0,
        End: rows.length - 1,
        PageDown: current + 10,
        PageUp: current - 10,
      }
      if (e.key in keys) {
        e.preventDefault()
        moveFocus(keys[e.key])
      }
    },
    [rows, moveFocus],
  )

  const set = (patch: Partial<DirectoryQuery>) => onQueryChange({ ...query, ...patch })
  const tripOptions: Array<{ value: DirectoryQuery['trip']; label: string }> = [
    { value: 'all', label: 'All trip types' },
    ...tripTypes.map((t) => ({ value: t.trip, label: t.label })),
  ]

  return (
    <section aria-labelledby="directory-title" className="flex min-h-0 flex-1 flex-col">
      <div className="border-b border-line px-4 pt-3 pb-3">
        <div className="mb-2.5 flex items-baseline justify-between gap-2">
          <h2 id="directory-title" className="text-sm font-bold text-ink">
            Nations
          </h2>
          <p className="num text-2xs text-ink-3" aria-live="polite">
            {rows.length} of {nations.length}
          </p>
        </div>
        <div role="search" className="space-y-2">
          <label className="relative block">
            <span className="sr-only">Search nation, city or code</span>
            <Search aria-hidden className="pointer-events-none absolute top-1/2 left-2.5 size-3.5 -translate-y-1/2 text-ink-3" />
            <input
              ref={searchRef}
              type="search"
              value={query.search}
              onChange={(e) => set({ search: e.target.value })}
              onKeyDown={(e) => {
                if (e.key === 'ArrowDown' && rows.length) {
                  e.preventDefault()
                  moveFocus(0)
                }
              }}
              placeholder="Search nation, city or code"
              autoComplete="off"
              spellCheck={false}
              className="h-8 w-full rounded border border-line bg-obsidian pr-8 pl-8 text-xs text-ink placeholder:text-ink-3 hover:border-line-strong"
            />
            {query.search && (
              <button
                type="button"
                onClick={() => set({ search: '' })}
                className="absolute top-1/2 right-1.5 grid size-5 -translate-y-1/2 place-items-center rounded text-ink-3 hover:text-ink"
                aria-label="Clear search"
              >
                <X aria-hidden className="size-3.5" />
              </button>
            )}
          </label>
          <div className="grid grid-cols-2 gap-2">
            <Select<string>
              label="Region"
              value={query.region}
              options={[{ value: 'all', label: 'All regions' }, ...regions.map((r) => ({ value: r, label: r }))]}
              onChange={(region) => set({ region })}
            />
            <Select<DirectoryQuery['trip']> label="Trip type" value={trip} options={tripOptions} onChange={(value) => set({ trip: value })} />
            <Select<StatusFilter> label="Status" value={query.status} options={STATUS_FILTERS} onChange={(status) => set({ status })} />
            <Select<SortKey> label="Sort" value={query.sort} options={SORT_KEYS} onChange={(sort) => set({ sort })} />
          </div>
        </div>
      </div>

      {rows.length === 0 ? (
        <div className="px-4 py-8 text-xs text-ink-2">
          <p>No nation matches these filters.</p>
          <button
            type="button"
            onClick={() => onQueryChange({ ...DEFAULT_QUERY, sort: query.sort })}
            className="mt-2 rounded border border-line-strong px-2 py-1 text-ink hover:border-ink-3"
          >
            Clear filters
          </button>
        </div>
      ) : (
        <ul aria-label="Nations" className="min-h-0 flex-1 overflow-y-auto overscroll-contain">
          {rows.map(({ nation: n, trip: shown }) => (
            <NationRow
              key={n.iso2}
              nation={n}
              trip={shown}
              onlyCity={n.city_count === 1 ? (cityNames.get(n.cities[0]) ?? null) : null}
              selected={n.iso2 === selectedIso}
              tabbable={n.iso2 === tabbableIso}
              requiredDays={requiredDays}
              age={formatAge(shown?.observed_at, nowMs)}
              ageShort={formatAgeShort(shown?.observed_at, nowMs)}
              registerRef={registerRef}
              onRowFocus={setFocusIso}
              onRowKeyDown={onRowKeyDown}
            />
          ))}
        </ul>
      )}
    </section>
  )
}
