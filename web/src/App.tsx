import { RotateCw } from 'lucide-react'
import { type ReactNode, Suspense, lazy, useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { LoadError, Loading, NoDataYet, Upgrading } from './components/DataState'
import { ErrorBoundary } from './components/ErrorBoundary'
import { DemoBanner, RefreshNotice } from './components/Notices'
import { StatusLine } from './components/StatusLine'
import { BrandMark } from './components/ui'
import { NationDirectory } from './features/directory/NationDirectory'
import { LooksFor } from './features/looksfor/LooksFor'
import { MapSection } from './features/map/MapSection'
import { TripTypeBar } from './features/map/TripTypeBar'
import { NationPanel } from './features/nation/NationPanel'
import { type DataError, useDashboardData } from './lib/data'
import { activeTripTypes } from './lib/deals'
import { DEFAULT_QUERY, type DirectoryQuery } from './lib/directory'
import { formatUtcDay, formatUtcTime, plural } from './lib/format'
import { type TripFilter, isTripFilter } from './lib/globeData'
import { useMediaQuery, useStoredState } from './lib/hooks'
import { type Route, type View, useHashRoute } from './lib/router'
import { cx } from './lib/status'

// The Health page (and its chart) loads only when its tab opens.
const TelemetryView = lazy(() => import('./features/telemetry/TelemetryView'))

/** Where the open nation covers the whole screen: the exact opposite of the sm breakpoint in its class list, (width >= 40rem). */
const PANEL_COVERS_PAGE = '(width < 40rem)'

const HOME_TITLE = 'SkyWatch flight deal monitor'
const VIEW_TITLES: Readonly<Record<Exclude<View, 'globe'>, string>> = {
  'looks-for': 'What SkyWatch looks for | SkyWatch',
  telemetry: 'Health | SkyWatch',
}

function isTypingTarget(el: EventTarget | null): boolean {
  if (!(el instanceof HTMLElement)) return false
  return el.isContentEditable || ['INPUT', 'TEXTAREA', 'SELECT'].includes(el.tagName)
}

/** The whole page while there is no summary to show (§10.1). */
function SummaryState({ error, onRetry }: { error: DataError | null; onRetry: () => void }) {
  if (error?.kind === 'missing') return <NoDataYet onCheck={onRetry} className="min-h-dvh" />
  if (error?.kind === 'upgrade') return <Upgrading onCheck={onRetry} className="min-h-dvh" />
  return <LoadError title="Could not load SkyWatch data" error={error?.message} onRetry={onRetry} className="min-h-dvh" />
}

/** A view that scrolls as a whole. When it fails, a message takes its place and the other views keep working. */
function TextView({ name, children }: { name: string; children: ReactNode }) {
  return (
    <div className="relative min-h-0 flex-1 overflow-y-auto bg-hull">
      <ErrorBoundary
        fallback={() => (
          <LoadError
            title={`Could not load ${name}`}
            error="This view failed to load. The other views keep working."
            onRetry={() => window.location.reload()}
          />
        )}
      >
        {children}
      </ErrorBoundary>
    </div>
  )
}

function ViewLink({ href, current, children }: { href: string; current: boolean; children: string }) {
  return (
    <a
      href={href}
      aria-current={current ? 'page' : undefined}
      className={cx('relative inline-flex h-11 items-center whitespace-nowrap md:h-16', current ? 'font-bold' : 'text-ink-2 hover:text-ink')}
    >
      {children}
      {current && <span aria-hidden className="absolute inset-x-0 bottom-0 h-1 bg-route" />}
    </a>
  )
}

export default function App() {
  const data = useDashboardData()
  const [route, navigate] = useHashRoute()
  const [filters, setFilters] = useState<DirectoryQuery>(DEFAULT_QUERY)
  const [storedTrip, setTrip] = useStoredState<TripFilter>('skywatch.globe.trip', 'all', isTripFilter)
  const searchRef = useRef<HTMLInputElement>(null)
  const { summary } = data

  const calendar = summary?.calendar ?? null
  const tripTypes = useMemo(() => (calendar ? activeTripTypes(calendar) : []), [calendar])
  // A trip type whose last slot has closed counts as all trips.
  const trip = tripTypes.some((t) => t.trip === storedTrip) ? storedTrip : 'all'
  const query = useMemo(() => ({ ...filters, trip }), [filters, trip])
  const openNation = route.view === 'globe' ? route.nation : null
  const nationName = openNation ? summary?.nations.find((n) => n.iso2 === openNation)?.name : undefined
  // The page behind a nation that covers it takes no focus and no clicks.
  const covered = useMediaQuery(PANEL_COVERS_PAGE) && openNation !== null
  // Without telemetry the status line says so itself; the notice speaks only of data that stays on screen.
  const refreshError = data.summaryError ?? (data.telemetry !== null ? data.telemetryError : null)

  const closeNation = useCallback(() => {
    const iso = route.nation
    navigate({ view: 'globe', nation: null, city: null })
    // Return keyboard focus to the row of the nation.
    if (iso) window.requestAnimationFrame(() => document.querySelector<HTMLElement>(`a[href="#nation/${iso}"]`)?.focus())
  }, [navigate, route.nation])

  const selectCity = useCallback(
    (iso2: string, city: string) => navigate({ view: 'globe', nation: iso2, city }),
    [navigate],
  )
  const toggleCity = useCallback(
    (city: string) => navigate({ ...route, city: route.city === city ? null : city } satisfies Route),
    [navigate, route],
  )

  // Below 1024 px the page scrolls as a whole, so a new view starts at the top, as it does in the panes above that.
  const shownView = useRef(route.view)
  useEffect(() => {
    if (shownView.current === route.view) return
    shownView.current = route.view
    if (window.scrollY > 0) window.scrollTo(0, 0)
  }, [route.view])

  useEffect(() => {
    document.title =
      route.view !== 'globe' ? VIEW_TITLES[route.view] : nationName ? `${nationName} | SkyWatch` : HOME_TITLE
  }, [route.view, nationName])

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === '/' && !isTypingTarget(e.target) && route.view === 'globe' && !covered) {
        e.preventDefault()
        searchRef.current?.focus()
      } else if (e.key === 'Escape' && openNation && !(isTypingTarget(e.target) && (e.target as HTMLInputElement).value)) {
        closeNation()
      }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [route.view, openNation, closeNation, covered])

  if (data.loading && !summary) return <Loading label="Loading SkyWatch…" className="min-h-dvh" />
  if (!summary) return <SummaryState error={data.summaryError} onRetry={data.reload} />

  const { origins } = summary.settings
  const { nations_total: nations, trips_total: trips } = summary.stats
  return (
    <div className="flex min-h-dvh flex-col lg:h-dvh">
      {route.view === 'globe' && !covered && (
        <a
          href="#directory-title"
          onClick={(e) => {
            e.preventDefault()
            searchRef.current?.focus()
          }}
          className="btn sr-only focus:not-sr-only focus:absolute focus:top-2 focus:left-2 focus:z-50"
        >
          Skip to the nation list
        </a>
      )}
      {/* On a phone the header and the status line would cover half the screen, so there they scroll with the page. */}
      <div inert={covered} className="z-30 md:max-lg:sticky md:max-lg:top-0">
        <DemoBanner mode={summary.mode} />
        <header className="flex flex-wrap items-center gap-x-8 bg-cloud px-4 md:px-6 xl:grid xl:grid-cols-[1fr_auto_1fr]">
          <p className="flex h-14 items-center gap-2.5 md:h-16">
            <BrandMark className="size-6 md:size-6.5" />
            <b className="text-lg md:text-2xl">SkyWatch</b>
            <span className="ml-1 text-xs text-ink-2 max-xl:hidden">
              {`${plural(origins.length, 'home airport')}, ${plural(nations, 'nation')}, ${plural(trips, 'trip')}`}
            </span>
          </p>
          <nav aria-label="Views" className="flex items-center gap-x-8 max-md:order-last max-md:w-full max-md:justify-between max-md:gap-x-4 max-[22.5rem]:text-xs">
            <ViewLink href="#globe" current={route.view === 'globe'}>
              Deal map
            </ViewLink>
            <ViewLink href="#looks-for" current={route.view === 'looks-for'}>
              What SkyWatch looks for
            </ViewLink>
            <ViewLink href="#telemetry" current={route.view === 'telemetry'}>
              Health
            </ViewLink>
          </nav>
          <div className="ml-auto flex items-center gap-4">
            <span className="text-xs text-ink-2 max-[22.5rem]:hidden md:max-lg:hidden">
              Updated <span className="max-md:hidden">{`${formatUtcDay(summary.generated_at)}, `}</span>
              {formatUtcTime(summary.generated_at)}
            </span>
            <button
              type="button"
              onClick={data.reload}
              className="btn btn-sm max-md:size-10 max-md:p-0"
              aria-label="Refresh data now"
              title="Refresh data now (it refreshes by itself every 10 minutes)"
            >
              <RotateCw aria-hidden className={cx('size-3.5', data.refreshing && 'animate-spin')} />
              <span className="max-md:hidden">Refresh</span>
            </button>
          </div>
        </header>
        {refreshError && <RefreshNotice error={refreshError} onRefresh={data.reload} />}
        {route.view !== 'telemetry' && (
          <StatusLine summary={summary} telemetry={data.telemetry} error={data.telemetryError} />
        )}
      </div>

      <main className="relative flex min-h-0 flex-1 flex-col">
        {route.view === 'telemetry' && (
          <TextView name="Health">
            <Suspense fallback={<Loading label="Loading Health…" />}>
              <TelemetryView telemetry={data.telemetry} summary={summary} telemetryError={data.telemetryError} onRetry={data.reload} />
            </Suspense>
          </TextView>
        )}
        {route.view === 'looks-for' && (
          <TextView name="What SkyWatch looks for">
            <LooksFor summary={summary} />
          </TextView>
        )}
        {route.view === 'globe' && (
          <div className="flex min-h-0 flex-1">
            <div inert={covered} className="flex min-w-0 flex-1 flex-col gap-4 p-4 lg:px-6 lg:pb-6">
              <TripTypeBar value={trip} tripTypes={tripTypes} points={summary.globe.points} onChange={setTrip} />
              <div
                className={cx(
                  'grid min-h-0 flex-1 grid-cols-1 gap-x-7 gap-y-6 lg:grid-cols-[18.75rem_minmax(0,1fr)]',
                  openNation ? 'xl:grid-cols-[20rem_minmax(0,1fr)] xl:gap-x-6' : 'xl:grid-cols-[22rem_minmax(0,1fr)]',
                )}
              >
                <div className="order-2 flex h-[80vh] min-h-0 flex-col lg:order-1 lg:h-auto">
                  <NationDirectory
                    nations={summary.nations}
                    points={summary.globe.points}
                    arcs={summary.globe.arcs}
                    requiredDays={summary.settings.min_baseline_days}
                    query={query}
                    onQueryChange={setFilters}
                    selectedIso={openNation}
                    searchRef={searchRef}
                  />
                </div>
                <div className="order-1 flex min-h-0 flex-col lg:order-2">
                  <MapSection
                    summary={summary}
                    trip={trip}
                    selectedNation={openNation}
                    selectedCity={openNation ? route.city : null}
                    onSelectCity={selectCity}
                  />
                </div>
              </div>
            </div>
            {openNation && (
              <div className="fixed inset-0 z-40 flex min-h-0 flex-col bg-hull shadow-[-8px_0_24px_rgba(15,42,61,.28)] sm:left-auto sm:w-120 lg:absolute xl:static xl:z-auto xl:shrink-0 xl:border-l xl:border-line xl:shadow-none">
                <NationPanel
                  iso2={openNation}
                  focusedCity={route.city}
                  summary={summary}
                  telemetry={data.telemetry}
                  onClose={closeNation}
                  onToggleCity={toggleCity}
                />
              </div>
            )}
          </div>
        )}
      </main>
    </div>
  )
}
