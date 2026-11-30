import { AlertTriangle, LoaderCircle, RotateCw } from 'lucide-react'
import { Suspense, lazy, useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { DemoBanner } from './components/DemoBanner'
import { TelemetryStrip } from './components/TelemetryStrip'
import { NationDirectory } from './features/directory/NationDirectory'
import { GlobeSection } from './features/globe/GlobeSection'
import { NationPanel } from './features/nation/NationPanel'
import { type DataError, useDashboardData } from './lib/data'
import { DEFAULT_QUERY, type DirectoryQuery } from './lib/directory'
import { formatUtc } from './lib/format'
import { type Route, useHashRoute } from './lib/router'
import { cx } from './lib/status'

// The telemetry view (and Recharts) loads only when its tab opens.
const TelemetryView = lazy(() => import('./features/telemetry/TelemetryView'))

function isTypingTarget(el: EventTarget | null): boolean {
  if (!(el instanceof HTMLElement)) return false
  return el.isContentEditable || ['INPUT', 'TEXTAREA', 'SELECT'].includes(el.tagName)
}

function BootScreen() {
  return (
    <div className="grid min-h-dvh place-items-center text-xs text-ink-2">
      <p className="inline-flex items-center gap-2" role="status">
        <LoaderCircle aria-hidden className="size-4 animate-spin text-ink-3" /> Loading the latest export…
      </p>
    </div>
  )
}

function FatalError({ error, onRetry }: { error: DataError | null; onRetry: () => void }) {
  return (
    <div className="grid min-h-dvh place-items-center p-6">
      <div role="alert" className="max-w-md space-y-3 rounded-md border border-alert/40 bg-panel p-5 text-xs text-ink-2">
        <p className="flex items-center gap-2 text-sm font-bold text-ink">
          <AlertTriangle aria-hidden className="size-4 text-alert" /> The dashboard data didn&apos;t load
        </p>
        <p>{error?.message ?? 'summary.json could not be loaded.'}.</p>
        <p>
          The pipeline exports <span className="num text-ink">data/summary.json</span> next to this page on every run. If this is a
          fresh deploy, run the scrape workflow once (or <span className="num">npm run sample-data</span> locally).
        </p>
        <button
          type="button"
          onClick={onRetry}
          className="inline-flex items-center gap-1.5 rounded border border-line-strong px-2 py-1 text-ink hover:border-ink-3"
        >
          <RotateCw aria-hidden className="size-3.5" /> Try again
        </button>
      </div>
    </div>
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

  const originNames = useMemo(
    () => Object.fromEntries((summary?.origins ?? []).map((o) => [o.iata, `${o.iata} · ${o.short_name}`])),
    [summary],
  )
  const openNation = route.view === 'globe' ? route.nation : null
  const nationName = openNation ? summary?.nations.find((n) => n.iso2 === openNation)?.name : undefined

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

  useEffect(() => {
    document.title =
      route.view === 'telemetry' ? 'Telemetry & Health · SkyWatch' : nationName ? `${nationName} · SkyWatch` : 'SkyWatch · Flight deal monitor'
  }, [route.view, nationName])

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === '/' && !isTypingTarget(e.target) && route.view === 'globe') {
        e.preventDefault()
        searchRef.current?.focus()
      } else if (e.key === 'Escape' && openNation && !(isTypingTarget(e.target) && (e.target as HTMLInputElement).value)) {
        closeNation()
      }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [route.view, openNation, closeNation])

  if (data.loading && !summary) return <BootScreen />
  if (!summary) return <FatalError error={data.summaryError} onRetry={data.reload} />

  return (
    <div className="flex min-h-dvh flex-col lg:h-dvh">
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
      <div className="z-30 bg-obsidian max-lg:sticky max-lg:top-0">
        <DemoBanner mode={summary.mode} />
        <header className="flex flex-wrap items-center gap-x-6 border-b border-line px-4">
          <p className="flex items-baseline gap-2 py-2">
            <span className="text-[0.9375rem] font-bold tracking-tight text-ink">SkyWatch</span>
            <span className="num text-2xs text-ink-3">
              {summary.settings.origins.length} airports × {summary.stats.nations_total} nations
            </span>
          </p>
          <nav aria-label="Views" className="flex items-center gap-5">
            <ViewLink href="#globe" current={route.view === 'globe'}>
              Deal globe
            </ViewLink>
            <ViewLink href="#telemetry" current={route.view === 'telemetry'}>
              Telemetry &amp; Health
            </ViewLink>
          </nav>
          <p className="ml-auto flex items-center gap-2 py-2 text-2xs text-ink-3">
            {data.summaryError && (
              <span className="inline-flex items-center gap-1 text-caution" role="status">
                <AlertTriangle aria-hidden className="size-3" /> Refresh failed; showing the previous export.
              </span>
            )}
            <span>
              Exported <span className="num text-ink-2">{formatUtc(summary.generated_at)}</span>
            </span>
            <button
              type="button"
              onClick={data.reload}
              className="inline-flex size-6 items-center justify-center rounded border border-line text-ink-2 hover:border-line-strong hover:text-ink"
              aria-label="Refresh data now"
              title="Refresh data now (auto-refreshes every 10 minutes)"
            >
              <RotateCw aria-hidden className={cx('size-3', data.refreshing && 'animate-spin')} />
            </button>
          </p>
        </header>
        <TelemetryStrip
          summary={summary}
          telemetry={data.telemetry}
          telemetryError={data.telemetryError}
          active={route.view === 'telemetry'}
        />
      </div>

      <main className="flex min-h-0 flex-1 flex-col">
        {route.view === 'telemetry' ? (
          <div className="min-h-0 flex-1 overflow-y-auto">
            <Suspense
              fallback={
                <p className="p-6 text-xs text-ink-3" role="status">
                  Loading telemetry…
                </p>
              }
            >
              <TelemetryView telemetry={data.telemetry} summary={summary} telemetryError={data.telemetryError} onRetry={data.reload} />
            </Suspense>
          </div>
        ) : (
          <div
            className={cx(
              'grid min-h-0 flex-1 grid-cols-1 lg:grid-cols-[22rem_minmax(0,1fr)]',
              openNation ? 'xl:grid-cols-[22rem_minmax(0,1fr)_minmax(30rem,38rem)]' : 'xl:grid-cols-[23.5rem_minmax(0,1fr)]',
            )}
          >
            <div className="order-2 flex h-[72vh] min-h-0 flex-col border-line bg-panel/50 lg:order-1 lg:h-auto lg:border-r">
              <NationDirectory
                nations={summary.nations}
                points={summary.globe.points}
                requiredDays={summary.settings.min_baseline_days}
                query={query}
                onQueryChange={setQuery}
                selectedIso={openNation}
                searchRef={searchRef}
              />
            </div>
            <div className="order-1 flex h-[58vh] min-h-0 lg:order-2 lg:h-auto">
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
                  originNames={originNames}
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
