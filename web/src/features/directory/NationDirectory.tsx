import { AlertTriangle, MapPinned, Search, X } from 'lucide-react'
import { type KeyboardEvent, type RefObject, memo, useCallback, useMemo, useRef, useState } from 'react'
import type { GlobePoint, NationSummary } from '../../types/bundles'
import { DeltaPill, NoDataPill, OriginBadge, WarmingPill } from '../../components/ui'
import { DEFAULT_QUERY, type DirectoryQuery, SORT_KEYS, STATUS_FILTERS, type SortKey, type StatusFilter, buildSearchIndex, queryNations, regionsOf } from '../../lib/directory'
import { nationPill, routeColor, warmupText } from '../../lib/deals'
import { formatPriceDeltaPrecise, formatUsd } from '../../lib/format'
import { cx } from '../../lib/status'

interface NationDirectoryProps {
  nations: readonly NationSummary[]
  points: readonly GlobePoint[]
  requiredDays: number
  query: DirectoryQuery
  onQueryChange: (q: DirectoryQuery) => void
  selectedIso: string | null
  searchRef?: RefObject<HTMLInputElement | null>
}

function rowLabel(n: NationSummary, requiredDays: number): string {
  const parts = [`${n.name} (${n.iso2})`, `${n.city_count} monitored ${n.city_count === 1 ? 'city' : 'cities'}`]
  if (n.cheapest) parts.push(`cheapest ${formatUsd(n.cheapest.price_usd)} from ${n.cheapest.origin}`)
  const kind = nationPill(n)
  if (kind === 'deal' && n.best_deal?.drop_pct !== null && n.best_deal) {
    parts.push(`best deal ${formatPriceDeltaPrecise(n.best_deal.drop_pct ?? 0)} versus median from ${n.best_deal.origin}`)
  } else if (kind === 'warming') {
    parts.push(warmupText(n.warmup_days, requiredDays))
  } else {
    parts.push('no current fares')
  }
  if (n.is_gateway) parts.push('served via a gateway airport')
  if (n.restricted) parts.push('restricted')
  return parts.join(', ')
}

const NationRow = memo(function NationRow({
  nation: n,
  selected,
  tabbable,
  requiredDays,
  registerRef,
  onRowFocus,
  onRowKeyDown,
}: {
  nation: NationSummary
  selected: boolean
  tabbable: boolean
  requiredDays: number
  registerRef: (iso2: string, el: HTMLAnchorElement | null) => void
  onRowFocus: (iso2: string) => void
  onRowKeyDown: (e: KeyboardEvent<HTMLAnchorElement>, iso2: string) => void
}) {
  const kind = nationPill(n)
  return (
    <li className="cv-auto" data-testid={`nation-row-${n.iso2}`} data-iso2={n.iso2}>
      <a
        ref={(el) => registerRef(n.iso2, el)}
        href={`#nation/${n.iso2}`}
        tabIndex={tabbable ? 0 : -1}
        aria-current={selected ? 'true' : undefined}
        aria-label={rowLabel(n, requiredDays)}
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
          {kind === 'deal' && n.best_deal && (
            <DeltaPill dropPct={n.best_deal.drop_pct ?? 0} color={routeColor(n.best_deal)} />
          )}
          {kind === 'warming' && <WarmingPill>{warmupText(n.warmup_days, requiredDays, true)}</WarmingPill>}
          {kind === 'nodata' && <NoDataPill />}
        </span>
        <span className="mt-1 flex items-center gap-3 text-2xs text-ink-2">
          <span className="w-14 shrink-0">
            {n.city_count} {n.city_count === 1 ? 'city' : 'cities'}
          </span>
          <span className="num w-[4.5rem] shrink-0 text-right text-xs text-ink">{formatUsd(n.cheapest?.price_usd)}</span>
          {n.best_origin ? <OriginBadge code={n.best_origin} title="Best origin airport" /> : <span className="text-ink-3">no fares</span>}
          {n.is_gateway && (
            <span className="ml-auto inline-flex items-center gap-1 text-ink-3" title={n.gateway_note ?? undefined}>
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

export function NationDirectory({ nations, points, requiredDays, query, onQueryChange, selectedIso, searchRef }: NationDirectoryProps) {
  const index = useMemo(() => buildSearchIndex(nations, points), [nations, points])
  const regions = useMemo(() => regionsOf(nations), [nations])
  const rows = useMemo(() => queryNations(nations, query, index), [nations, query, index])
  const [focusIso, setFocusIso] = useState<string | null>(null)
  const refs = useRef(new Map<string, HTMLAnchorElement>())

  const registerRef = useCallback((iso2: string, el: HTMLAnchorElement | null) => {
    if (el) refs.current.set(iso2, el)
    else refs.current.delete(iso2)
  }, [])

  // Roving tabindex: one row is in the tab order (focused, else selected, else first visible).
  const tabbableIso =
    (focusIso && rows.some((r) => r.iso2 === focusIso) && focusIso) ||
    (selectedIso && rows.some((r) => r.iso2 === selectedIso) && selectedIso) ||
    rows[0]?.iso2 ||
    null

  const moveFocus = useCallback(
    (to: number) => {
      const target = rows[Math.max(0, Math.min(rows.length - 1, to))]
      if (!target) return
      setFocusIso(target.iso2)
      refs.current.get(target.iso2)?.focus()
    },
    [rows],
  )

  // Arrow keys / Home / End / PageUp / PageDown move through the list (roving tabindex).
  const onRowKeyDown = useCallback(
    (e: KeyboardEvent<HTMLAnchorElement>, iso2: string) => {
      const current = rows.findIndex((r) => r.iso2 === iso2)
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

  const filtered = query.search !== '' || query.region !== 'all' || query.status !== 'all'
  const set = (patch: Partial<DirectoryQuery>) => onQueryChange({ ...query, ...patch })

  return (
    <section aria-labelledby="directory-title" className="flex min-h-0 flex-1 flex-col">
      <div className="border-b border-line px-4 pt-3 pb-3">
        <div className="mb-2.5 flex items-baseline justify-between gap-2">
          <h2 id="directory-title" className="text-sm font-bold text-ink">
            Tracked nations
          </h2>
          <p className="num text-2xs text-ink-3" aria-live="polite">
            {rows.length === nations.length ? `${nations.length} nations` : `${rows.length} of ${nations.length} shown`}
          </p>
        </div>
        <div role="search" className="space-y-2">
          <label className="relative block">
            <span className="sr-only">Search nations, cities or codes</span>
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
              placeholder="Nation, city or code  ( / )"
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
          <div className="grid grid-cols-3 gap-2">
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
      </div>

      {rows.length === 0 ? (
        <div className="px-4 py-8 text-xs text-ink-2">
          <p>No tracked nation matches these filters.</p>
          {filtered && (
            <button
              type="button"
              onClick={() => onQueryChange({ ...DEFAULT_QUERY, sort: query.sort })}
              className="mt-2 rounded border border-line-strong px-2 py-1 text-ink hover:border-ink-3"
            >
              Clear filters
            </button>
          )}
        </div>
      ) : (
        <ul aria-label="Nations" className="min-h-0 flex-1 overflow-y-auto overscroll-contain">
          {rows.map((n) => (
            <NationRow
              key={n.iso2}
              nation={n}
              selected={n.iso2 === selectedIso}
              tabbable={n.iso2 === tabbableIso}
              requiredDays={requiredDays}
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
