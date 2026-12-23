import { AlertTriangle, RotateCw } from 'lucide-react'
import { type ReactNode, Suspense, lazy, useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { LoadError, Loading, NoDataYet, Upgrading } from './components/DataState'
import { DemoBanner } from './components/DemoBanner'
import { ErrorBoundary } from './components/ErrorBoundary'
import { TelemetryStrip } from './components/TelemetryStrip'
import { NationDirectory } from './features/directory/NationDirectory'
import { GlobeSection } from './features/globe/GlobeSection'
import { LooksFor } from './features/looksfor/LooksFor'
import { NationPanel } from './features/nation/NationPanel'
import { type DataError, useDashboardData } from './lib/data'
import { activeTripTypes } from './lib/deals'
import { DEFAULT_QUERY, type DirectoryQuery } from './lib/directory'
import { formatUtc, plural } from './lib/format'
import { useMediaQuery } from './lib/hooks'
import { type Route, type View, useHashRoute } from './lib/router'
import { cx } from './lib/status'

// The telemetry view (and Recharts) loads only when its tab opens.
const TelemetryView = lazy(() => import('./features/telemetry/TelemetryView'))

/** Where the open nation panel covers the whole screen: the exact opposite of the sm breakpoint in its class list, (width >= 40rem). */
const PANEL_COVERS_PAGE = '(width < 40rem)'

const VIEW_TITLES: Readonly<Record<Exclude<View, 'globe'>, string>> = {
  'looks-for': 'What SkyWatch looks for · SkyWatch',
  telemetry: 'Telemetry & Health · SkyWatch',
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
    <div className="min-h-0 flex-1 overflow-y-auto">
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

/** A refresh after a good load failed: the old data stays on screen (§10.1). */
function RefreshNotice({ error }: { error: DataError }) {
  if (error.kind === 'upgrade') {
    return (
      <span className="inline-flex items-center gap-2 text-caution" role="status">
        <AlertTriangle aria-hidden className="size-3" />
        <span>The data format changed. Reload the page.</span>
        <button
          type="button"
          onClick={() => window.location.reload()}
          className="rounded border border-caution/50 px-1.5 py-0.5 text-ink hover:border-caution"
        >
          Reload
        </button>
      </span>
    )
  }
  return (
    <span className="inline-flex items-center gap-1 text-caution" role="status">
      <AlertTriangle aria-hidden className="size-3" />
      <span>Refresh failed; showing the previous data.</span>
    </span>
  )
}

function ViewLink({ href, current, children }: { href: string; current: boolean; children: string }) {
  return (
    <a
      href={href}
      aria-current={current ? 'page' : undefined}
      className={cx(
        'relative inline-flex h-10 items-center px-1 text-xs transition-colors',
        current ? 'font-bold text-ink' : 'text-ink-2 hover:text-ink',
      )}
    >
      {children}
      {current && <span aria-hidden className="absolute inset-x-0 -bottom-px h-0.5 rounded-full bg-select" />}
    </a>
  )
}

export default function App() {
  const data = useDashboardData()
  const [route, navigate] = useHashRoute()
  const [query, setQuery] = useState<DirectoryQuery>(DEFAULT_QUERY)
  const searchRef = useRef<HTMLInputElement>(null)
  const { summary } = data

  const calendar = summary?.calendar ?? null
  const tripTypes = useMemo(() => (calendar ? activeTripTypes(calendar) : []), [calendar])
  const openNation = route.view === 'globe' ? route.nation : null
  const nationName = openNation ? summary?.nations.find((n) => n.iso2 === openNation)?.name : undefined
  // The page behind a full-screen panel takes no focus and no clicks.
  const covered = useMediaQuery(PANEL_COVERS_PAGE) && openNation !== null
  // Without telemetry the strip says so itself; the header speaks only of data that stays on screen.
  const refreshError = data.summaryError ?? (data.telemetry !== null ? data.telemetryError : null)

  const closeNation = useCallback(() => {
    const iso = route.nation
    navigate({ view: 'globe', nation: null, city: null })
    // Return keyboard focus to the nation's directory row.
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
      route.view !== 'globe' ? VIEW_TITLES[route.view] : nationName ? `${nationName} · SkyWatch` : 'SkyWatch · Flight deal monitor'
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

  return (
    <div className="flex min-h-dvh flex-col lg:h-dvh">
      {route.view === 'globe' && !covered && (
        <a
          href="#directory-title"
          onClick={(e) => {
            e.preventDefault()
            searchRef.current?.focus()
          }}
          className="sr-only focus:not-sr-only focus:absolute focus:top-2 focus:left-2 focus:z-50 focus:rounded focus:bg-panel focus:px-3 focus:py-2 focus:text-xs"
        >
          Skip to nation directory
        </a>
      )}
      {/* On a phone the header and the strip would cover half the screen, so there they scroll with the page. */}
      <div inert={covered} className="z-30 bg-obsidian md:max-lg:sticky md:max-lg:top-0">
        <DemoBanner mode={summary.mode} />
        <header className="flex flex-wrap items-center gap-x-6 border-b border-line px-4">
          <p className="flex items-baseline gap-2 py-2">
            <span className="text-[0.9375rem] font-bold tracking-tight text-ink">SkyWatch</span>
            <span className="num text-2xs text-ink-3">
              {`${plural(summary.settings.origins.length, 'home airport')} · ${plural(summary.stats.nations_total, 'nation')} · ${plural(summary.stats.trips_total, 'trip')}`}
            </span>
          </p>
          <nav aria-label="Views" className="flex flex-wrap items-center gap-x-5">
            <ViewLink href="#globe" current={route.view === 'globe'}>
              Deal globe
            </ViewLink>
            <ViewLink href="#looks-for" current={route.view === 'looks-for'}>
              What SkyWatch looks for
            </ViewLink>
            <ViewLink href="#telemetry" current={route.view === 'telemetry'}>
              Telemetry &amp; Health
            </ViewLink>
          </nav>
          <div className="ml-auto flex flex-wrap items-center gap-2 py-2 text-2xs text-ink-3">
            {refreshError && <RefreshNotice error={refreshError} />}
            <span>
              Updated <span className="num text-ink-2">{formatUtc(summary.generated_at)}</span>
            </span>
            <button
              type="button"
              onClick={data.reload}
              className="inline-flex size-6 items-center justify-center rounded border border-line text-ink-2 hover:border-line-strong hover:text-ink"
              aria-label="Refresh data now"
              title="Refresh data now (it refreshes by itself every 10 minutes)"
            >
              <RotateCw aria-hidden className={cx('size-3', data.refreshing && 'animate-spin')} />
            </button>
          </div>
        </header>
        <TelemetryStrip
          summary={summary}
          telemetry={data.telemetry}
          telemetryError={data.telemetryError}
          active={route.view === 'telemetry'}
        />
      </div>

      <main className="flex min-h-0 flex-1 flex-col">
        {route.view === 'telemetry' && (
          <TextView name="Telemetry & Health">
            <Suspense fallback={<Loading label="Loading telemetry…" />}>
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
          <div
            className={cx(
              'grid min-h-0 flex-1 grid-cols-1 lg:grid-cols-[22rem_minmax(0,1fr)]',
              openNation ? 'xl:grid-cols-[22rem_minmax(0,1fr)_minmax(30rem,38rem)]' : 'xl:grid-cols-[23.5rem_minmax(0,1fr)]',
            )}
          >
            <div inert={covered} className="order-2 flex h-[72vh] min-h-0 flex-col border-line bg-panel/50 lg:order-1 lg:h-auto lg:border-r">
              <NationDirectory
                nations={summary.nations}
                points={summary.globe.points}
                arcs={summary.globe.arcs}
                tripTypes={tripTypes}
                requiredDays={summary.settings.min_baseline_days}
                query={query}
                onQueryChange={setQuery}
                selectedIso={openNation}
                searchRef={searchRef}
              />
            </div>
            <div inert={covered} className="order-1 flex h-[58vh] min-h-0 lg:order-2 lg:h-auto">
              <GlobeSection
                summary={summary}
                selectedNation={openNation}
                selectedCity={openNation ? route.city : null}
                onSelectCity={selectCity}
              />
            </div>
            {openNation && (
              <div className="glass fixed inset-0 z-40 flex min-h-0 flex-col sm:left-auto sm:w-[38rem] sm:max-w-full sm:border-y-0 sm:border-r-0 xl:static xl:z-auto xl:order-3 xl:w-auto xl:border-y-0 xl:border-r-0 xl:bg-panel/70">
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
