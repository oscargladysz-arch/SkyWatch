import { AlertTriangle, ChevronDown, Search, X } from 'lucide-react'
import { type KeyboardEvent, type RefObject, memo, useCallback, useLayoutEffect, useMemo, useRef, useState } from 'react'
import type { GlobeArc, GlobePoint, NationSummary, TripRef } from '../../types/bundles'
import { Tag, Verdict } from '../../components/ui'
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
import { warmupText } from '../../lib/deals'
import { formatAge, formatAgeShort, formatPriceDelta, formatUsd } from '../../lib/format'
import { useNow } from '../../lib/hooks'
import { cx } from '../../lib/status'
import { listLabel } from '../../lib/tripText'

/** The ages of the prices count from a clock that ticks once a minute. */
const CLOCK_MS = 60_000

interface NationDirectoryProps {
  nations: readonly NationSummary[]
  points: readonly GlobePoint[]
  arcs: readonly GlobeArc[]
  requiredDays: number
  /** Search, filters and order, and the trip type of the page. */
  query: DirectoryQuery
  onQueryChange: (q: DirectoryQuery) => void
  selectedIso: string | null
  searchRef?: RefObject<HTMLInputElement | null>
}

/** "26% below usual", "12% above usual", or "warming up, 2 of 7 days". */
function verdictText(t: TripRef, requiredDays: number): string {
  const drop = t.scores.drop_pct
  const text = t.status === 'VERIFIED' && drop !== null ? formatPriceDelta(drop) : warmupText(t.sample_days, requiredDays)
  return text.charAt(0).toLowerCase() + text.slice(1)
}

/** "{Nation}, {City}: {label}, ${price}, 26% below usual, checked 3 days ago" or "{Nation}, {City}: no price" (§10.6). */
function rowLabel(n: NationSummary, trip: TripRef | null, city: string | null, requiredDays: number, age: string): string {
  const who = city ? `${n.name}, ${city}` : n.name
  if (!trip) return `${who}: no price`
  return `${who}: ${trip.label}, ${formatUsd(trip.price_usd)}, ${verdictText(trip, requiredDays)}, checked ${age}`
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
  /** The age of the trip's price, "3 days ago" and "3 d ago": texts, so a tick of the clock re-renders only the rows that change. */
  age: string
  ageShort: string
  registerRef: (iso2: string, el: HTMLAnchorElement | null) => void
  onRowFocus: (iso2: string) => void
  onRowKeyDown: (e: KeyboardEvent<HTMLAnchorElement>, iso2: string) => void
}) {
  const city = trip?.city_name ?? onlyCity
  const what = trip ? listLabel(trip.label) : 'no trip has a price'
  return (
    <li className="cv-auto" data-testid={`nation-row-${n.iso2}`} data-iso2={n.iso2}>
      <a
        ref={(el) => registerRef(n.iso2, el)}
        href={`#nation/${n.iso2}`}
        tabIndex={tabbable ? 0 : -1}
        aria-current={selected ? 'true' : undefined}
        aria-label={rowLabel(n, trip, city, requiredDays, age)}
        onFocus={() => onRowFocus(n.iso2)}
        onKeyDown={(e) => onRowKeyDown(e, n.iso2)}
        className={cx(
          'flex h-15 flex-col justify-center gap-0.5 -outline-offset-3',
          selected ? 'rounded-md border-2 border-route bg-hull px-2.5' : 'border-b border-line px-3 hover:bg-foam',
        )}
      >
        <span className="flex items-baseline gap-2">
          <b className="min-w-0 truncate">{n.name}</b>
          <span className="text-xs text-ink-2">{n.iso2}</span>
          {n.restricted && (
            <span aria-hidden className="shrink-0 self-center" title={n.restriction_note ?? 'Restricted'}>
              <AlertTriangle className="size-3.5 text-caution" strokeWidth={2.25} />
            </span>
          )}
          {n.is_gateway && <Tag title={n.gateway_note ?? undefined}>Gateway</Tag>}
          {trip && (
            <>
              <span className="ml-auto shrink-0 text-xs text-ink-2" title={`Checked ${age}`}>
                {ageShort}
              </span>
              <b className="shrink-0 text-lg">{formatUsd(trip.price_usd)}</b>
            </>
          )}
        </span>
        <span className="flex items-center justify-between gap-2">
          <span className="min-w-0 truncate text-xs text-ink-2">{city === null ? what.charAt(0).toUpperCase() + what.slice(1) : `${city}, ${what}`}</span>
          <Verdict trip={trip} requiredDays={requiredDays} short />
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
    <span className="relative grid min-w-0">
      <select aria-label={label} value={value} onChange={(e) => onChange(e.target.value as T)} className="field min-w-0 appearance-none truncate pr-4.5 pl-1.75 text-xs">
        {options.map((o) => (
          <option key={o.value} value={o.value}>
            {o.label}
          </option>
        ))}
      </select>
      <ChevronDown aria-hidden className="pointer-events-none absolute top-3 right-1.5 size-3" />
    </span>
  )
}

export function NationDirectory({ nations, points, arcs, requiredDays, query, onQueryChange, selectedIso, searchRef }: NationDirectoryProps) {
  const index = useMemo(() => buildSearchIndex(nations, points), [nations, points])
  const trips = useMemo(() => tripsByNation(arcs), [arcs])
  const eligibility = useMemo(() => eligibleTripsByNation(points), [points])
  const cityNames = useMemo(() => new Map(points.map((p) => [p.city, p.city_name])), [points])
  const regions = useMemo(() => regionsOf(nations), [nations])
  const rows = useMemo(() => directoryRows(nations, trips, query, index, eligibility), [nations, trips, query, index, eligibility])
  const nowMs = useNow(CLOCK_MS)
  const [focusIso, setFocusIso] = useState<string | null>(null)
  const refs = useRef(new Map<string, HTMLAnchorElement>())

  const listRef = useRef<HTMLUListElement>(null)

  // A nation opened from the map or a link can be far down the list. Only the list moves, never the page.
  useLayoutEffect(() => {
    const list = listRef.current
    const row = selectedIso === null ? undefined : refs.current.get(selectedIso)
    if (!list || !row) return
    const [frame, at] = [list.getBoundingClientRect(), row.getBoundingClientRect()]
    if (at.top < frame.top || at.bottom > frame.bottom) list.scrollTop += at.top - frame.top - (frame.height - at.height) / 2
  }, [selectedIso])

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

  return (
    <section aria-labelledby="directory-title" className="flex min-h-0 flex-1 flex-col gap-2">
      <div className="flex items-baseline justify-between gap-2">
        <h2 id="directory-title" className="text-lg font-bold">
          Nations
        </h2>
        <p className="text-xs text-ink-2" aria-live="polite">
          {rows.length} of {nations.length}
        </p>
      </div>
      <div role="search" className="flex flex-col gap-1.5">
        <div className="relative">
          <Search aria-hidden className="pointer-events-none absolute top-3 left-3 size-4 text-ink-2" />
          <input
            ref={searchRef}
            type="search"
            aria-label="Search nation, city or code"
            aria-keyshortcuts="/"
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
            className="field h-10 w-full appearance-none pr-10 pl-9 placeholder:text-ink-2 [&::-webkit-search-cancel-button]:hidden"
          />
          {query.search ? (
            <button type="button" onClick={() => set({ search: '' })} className="absolute inset-y-0 right-0 grid w-10 place-items-center" aria-label="Clear search">
              <X aria-hidden className="size-4" />
            </button>
          ) : (
            <kbd aria-hidden className="pointer-events-none absolute top-2.5 right-3 rounded-[3px] border border-line px-1.5 font-sans text-xs text-ink-2 max-lg:hidden">
              /
            </kbd>
          )}
        </div>
        <div className="grid grid-cols-3 gap-1.5">
          <Select<string>
            label="Region"
            value={query.region}
            options={[{ value: 'all', label: 'All regions' }, ...regions.map((r) => ({ value: r, label: r }))]}
            onChange={(region) => set({ region })}
          />
          <Select<StatusFilter> label="Status" value={query.status} options={STATUS_FILTERS} onChange={(status) => set({ status })} />
          <Select<SortKey> label="Sort" value={query.sort} options={SORT_KEYS} onChange={(sort) => set({ sort })} />
        </div>
      </div>

      {rows.length === 0 ? (
        <div className="flex flex-col items-start gap-2.5 py-4">
          <p>No nation matches these filters.</p>
          <button type="button" onClick={() => onQueryChange({ ...DEFAULT_QUERY, trip: query.trip, sort: query.sort })} className="btn">
            Clear filters
          </button>
        </div>
      ) : (
        <ul ref={listRef} aria-label="Nations" className="relative min-h-0 flex-1 overflow-y-auto overscroll-contain border-t border-line">
          {rows.map(({ nation: n, trip }) => (
            <NationRow
              key={n.iso2}
              nation={n}
              trip={trip}
              onlyCity={n.city_count === 1 ? (cityNames.get(n.cities[0]) ?? null) : null}
              selected={n.iso2 === selectedIso}
              tabbable={n.iso2 === tabbableIso}
              requiredDays={requiredDays}
              age={formatAge(trip?.observed_at, nowMs)}
              ageShort={formatAgeShort(trip?.observed_at, nowMs)}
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
