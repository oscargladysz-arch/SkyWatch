import { Globe2, LoaderCircle, RotateCw } from 'lucide-react'
import { Suspense, lazy, useCallback, useMemo, useRef, useState } from 'react'
import type { GlobeArc, OriginCode, SummaryBundle } from '../../types/bundles'
import { ErrorBoundary } from '../../components/ErrorBoundary'
import { DeltaPill, OriginBadge } from '../../components/ui'
import { type ColorMode, routeColor } from '../../lib/deals'
import { formatInt, formatUsd } from '../../lib/format'
import { type OriginFilter, type PointView, arcsByCity, pointView, selectArcs } from '../../lib/globeData'
import { useElementSize, usePrefersReducedMotion, useStoredState } from '../../lib/hooks'
import { hasWebGL } from '../../lib/webgl'
import type { ArcDatum, CityDatum, FlyTarget, HubDatum, PointDatum } from './DealGlobe'
import { AutoRotateSwitch, ColorLegend, DealSlider, ModeToggle, OriginPills } from './GlobeControls'
import { arcTooltip, cityTooltip, hubTooltip } from './tooltips'

// Code-split: three.js + globe.gl + country shapes load only when the globe can render.
const DealGlobe = lazy(() => import('./DealGlobe'))

const ORIGIN_VALUES: readonly string[] = ['ALL', 'EWR', 'JFK', 'PHL', 'IAD', 'BWI', 'DCA']
const isOriginFilter = (v: unknown): v is OriginFilter => typeof v === 'string' && ORIGIN_VALUES.includes(v)
const isMode = (v: unknown): v is ColorMode => v === 'strict' || v === 'preview'
const isMinDrop = (v: unknown): v is number => typeof v === 'number' && v >= 0 && v <= 40 && v % 5 === 0
const isBool = (v: unknown): v is boolean => typeof v === 'boolean'

interface GlobeSectionProps {
  summary: SummaryBundle
  selectedNation: string | null
  selectedCity: string | null
  onSelectCity: (iso2: string, city: string) => void
}

function TopDeals({ summary }: { summary: SummaryBundle }) {
  const deals = useMemo(
    () =>
      summary.globe.arcs
        .filter((a) => a.is_city_best && a.status === 'VERIFIED' && a.drop_pct !== null)
        .sort((a, b) => (b.drop_pct ?? 0) - (a.drop_pct ?? 0))
        .slice(0, 8),
    [summary],
  )
  const names = useMemo(() => new Map(summary.globe.points.map((p) => [p.city, p])), [summary])
  if (!deals.length) return <p className="text-xs text-ink-3">No verified deals yet; baselines are still warming up.</p>
  return (
    <ol className="divide-y divide-line/70" aria-label="Top deals right now">
      {deals.map((a) => {
        const p = names.get(a.city)
        return (
          <li key={a.key}>
            <a href={`#nation/${a.iso2}/${a.city}`} className="flex items-center gap-2 py-1.5 text-xs hover:text-select">
              <OriginBadge code={a.origin} />
              <span className="min-w-0 flex-1 truncate text-ink">
                {p?.city_name ?? a.city}, <span className="text-ink-2">{p?.nation ?? a.iso2}</span>
              </span>
              <span className="num text-ink">{formatUsd(a.price_usd)}</span>
              <DeltaPill dropPct={a.drop_pct ?? 0} color={routeColor(a)} />
            </a>
          </li>
        )
      })}
    </ol>
  )
}

function GlobeFallback({ title, detail, summary, onRetry }: { title: string; detail: string; summary: SummaryBundle; onRetry?: () => void }) {
  return (
    <div className="absolute inset-0 grid place-items-center overflow-y-auto p-6" data-testid="deal-globe-fallback">
      <div className="w-full max-w-md space-y-3">
        <p className="flex items-center gap-2 text-sm font-bold text-ink">
          <Globe2 aria-hidden className="size-4 text-ink-3" /> {title}
        </p>
        <p className="text-xs text-ink-2">{detail}</p>
        {onRetry && (
          <button type="button" onClick={onRetry} className="inline-flex items-center gap-1.5 rounded border border-line-strong px-2 py-1 text-xs text-ink hover:border-ink-3">
            <RotateCw aria-hidden className="size-3.5" /> Try the globe again
          </button>
        )}
        <div className="rounded-md border border-line bg-panel/80 p-3">
          <p className="mb-1 text-2xs text-ink-3">Best verified deals right now</p>
          <TopDeals summary={summary} />
        </div>
      </div>
    </div>
  )
}

export function GlobeSection({ summary, selectedNation, selectedCity, onSelectCity }: GlobeSectionProps) {
  const [origin, setOrigin] = useStoredState<OriginFilter>('skywatch.globe.origin', 'ALL', isOriginFilter)
  const [mode, setMode] = useStoredState<ColorMode>('skywatch.globe.mode', 'strict', isMode)
  const [minDrop, setMinDrop] = useStoredState<number>('skywatch.globe.minDrop', 0, isMinDrop)
  const [autoRotate, setAutoRotate] = useStoredState<boolean>('skywatch.globe.autoRotate', true, isBool)
  const [hoverCity, setHoverCity] = useState<string | null>(null)
  const reducedMotion = usePrefersReducedMotion()
  const webgl = useMemo(() => hasWebGL(), [])
  const frameRef = useRef<HTMLDivElement>(null)
  const size = useElementSize(frameRef)
  const clearTimer = useRef<number | undefined>(undefined)
  const requiredDays = summary.settings.min_baseline_days

  // ---- stable per-export data
  const byCity = useMemo(() => arcsByCity(summary.globe.arcs), [summary])
  const cityIndex = useMemo(() => new Map(summary.globe.points.map((p) => [p.city, p])), [summary])
  const nationNames = useMemo(() => new Map(summary.nations.map((n) => [n.iso2, n.name])), [summary])
  const hubs = useMemo<HubDatum[]>(() => summary.origins.map((o) => ({ kind: 'hub', origin: o })), [summary])
  const cities = useMemo<CityDatum[]>(() => summary.globe.points.map((p) => ({ kind: 'city', point: p })), [summary])
  const arcData = useMemo(() => {
    const originAt = new Map(summary.origins.map((o) => [o.iata, o]))
    const m = new Map<string, ArcDatum>()
    for (const a of summary.globe.arcs) {
      const o = originAt.get(a.origin)
      const p = cityIndex.get(a.city)
      if (o && p) m.set(a.key, { arc: a, startLat: o.lat, startLng: o.lon, endLat: p.lat, endLng: p.lon })
    }
    return m
  }, [summary, cityIndex])
  const faresByOrigin = useMemo(() => {
    const m = new Map<string, number>()
    for (const a of summary.globe.arcs) m.set(a.origin, (m.get(a.origin) ?? 0) + 1)
    return m
  }, [summary])

  // ---- clutter control
  const focusCity = hoverCity ?? selectedCity
  const visibleArcs = useMemo(() => {
    const picked = selectArcs(summary.globe.arcs, { origin, minDrop, focusCity })
    return picked.map((a) => arcData.get(a.key)).filter((d): d is ArcDatum => d !== undefined)
  }, [summary, origin, minDrop, focusCity, arcData])
  const pointViews = useMemo(() => {
    const m = new Map<string, PointView>()
    for (const p of summary.globe.points) m.set(p.city, pointView(byCity.get(p.city), origin, minDrop, mode))
    return m
  }, [summary, byCity, origin, minDrop, mode])

  // ---- camera target (selected city, else nation centroid)
  const selected = selectedCity ? cityIndex.get(selectedCity) : undefined
  const nationCentroid = selectedNation ? summary.nations.find((n) => n.iso2 === selectedNation)?.centroid : undefined
  const flyTo = useMemo<FlyTarget | null>(() => {
    if (selected) return { lat: selected.lat, lng: selected.lon, altitude: 1.55 }
    if (nationCentroid) return { lat: nationCentroid.lat, lng: nationCentroid.lon, altitude: 1.75 }
    return null
  }, [selected, nationCentroid])

  // ---- hover (short grace period so moving between an arc and its dot doesn't flicker)
  const onHoverCity = useCallback((city: string | null) => {
    window.clearTimeout(clearTimer.current)
    if (city) setHoverCity(city)
    else clearTimer.current = window.setTimeout(() => setHoverCity(null), 140)
  }, [])
  const onSelectHub = useCallback((code: OriginCode) => setOrigin(origin === code ? 'ALL' : code), [origin, setOrigin])

  // ---- tooltips
  const arcTip = useCallback(
    (d: ArcDatum) => {
      const p = cityIndex.get(d.arc.city)
      return arcTooltip(d.arc, p?.city_name ?? d.arc.city, nationNames.get(d.arc.iso2) ?? d.arc.iso2, mode, requiredDays)
    },
    [cityIndex, nationNames, mode, requiredDays],
  )
  const pointTip = useCallback(
    (d: PointDatum) =>
      d.kind === 'hub'
        ? hubTooltip(d.origin, faresByOrigin.get(d.origin.iata) ?? 0, origin === d.origin.iata)
        : cityTooltip(d.point, byCity.get(d.point.city)?.length ?? 0, mode, requiredDays),
    [faresByOrigin, origin, byCity, mode, requiredDays],
  )

  const drawn = visibleArcs.length
  const scopeText =
    origin === 'ALL' ? 'best fare per city' : `from ${origin}`
  const describe = (arcs: readonly GlobeArc[]) =>
    `${formatInt(arcs.length)} route${arcs.length === 1 ? '' : 's'} drawn, ${scopeText}${minDrop > 0 ? `, at least ${minDrop}% below median` : ''}`

  return (
    <section aria-label="3D deal globe" className="relative min-h-[24rem] flex-1 overflow-hidden bg-[radial-gradient(ellipse_at_60%_45%,#0b1526_0%,#060a12_70%)]">
      <div ref={frameRef} className="absolute inset-0">
        {!webgl ? (
          <GlobeFallback
            summary={summary}
            title="3D globe unavailable"
            detail="This browser has WebGL turned off or unsupported, so the globe can't render. Every nation and route is still in the directory and drill-downs."
          />
        ) : (
          <ErrorBoundary
            fallback={(_, reset) => (
              <GlobeFallback
                summary={summary}
                title="The 3D globe stopped"
                detail="The globe failed to load or lost its WebGL context. The directory and drill-downs keep working."
                onRetry={reset}
              />
            )}
          >
            <Suspense
              fallback={
                <div className="absolute inset-0 grid place-items-center text-xs text-ink-3">
                  <span className="inline-flex items-center gap-2">
                    <LoaderCircle aria-hidden className="size-4 animate-spin" /> Loading the globe…
                  </span>
                </div>
              }
            >
              {size.width > 0 && size.height > 0 && (
                <div role="img" aria-label={`Globe of flight routes from six East Coast airports: ${describe(visibleArcs.map((d) => d.arc))}. Use the nation directory for keyboard access.`}>
                  <DealGlobe
                    width={size.width}
                    height={size.height}
                    hubs={hubs}
                    cities={cities}
                    arcs={visibleArcs}
                    pointViews={pointViews}
                    mode={mode}
                    focusCity={focusCity}
                    selectedCity={selectedCity}
                    selectedNation={selectedNation}
                    flyTo={flyTo}
                    originFilter={origin}
                    autoRotate={autoRotate && !selectedNation}
                    reducedMotion={reducedMotion}
                    arcTooltip={arcTip}
                    pointTooltip={pointTip}
                    onHoverCity={onHoverCity}
                    onSelectCity={onSelectCity}
                    onSelectHub={onSelectHub}
                  />
                </div>
              )}
            </Suspense>
          </ErrorBoundary>
        )}
      </div>

      {/* Controls float over the globe; the empty band between them passes pointer events through. */}
      <div className="pointer-events-none absolute inset-x-0 top-0 z-10 flex flex-wrap items-start justify-between gap-2 p-3">
        <div className="glass pointer-events-auto rounded-full p-1">
          <OriginPills origins={summary.origins} value={origin} onChange={setOrigin} />
        </div>
        <div className="glass pointer-events-auto flex flex-wrap items-center gap-1.5 rounded-full p-1">
          <ModeToggle value={mode} onChange={setMode} />
          <AutoRotateSwitch checked={autoRotate && !reducedMotion} onChange={setAutoRotate} disabled={reducedMotion} />
        </div>
      </div>
      <div className="pointer-events-none absolute inset-x-0 bottom-0 z-10 flex flex-wrap items-end justify-between gap-2 p-3">
        <div className="glass pointer-events-auto rounded-md px-3 py-2.5">
          <ColorLegend mode={mode} />
        </div>
        <div className="glass pointer-events-auto space-y-1 rounded-md px-3 py-2.5">
          <DealSlider value={minDrop} onChange={setMinDrop} />
          <p className="num text-2xs text-ink-3" aria-live="polite">
            {formatInt(drawn)} route{drawn === 1 ? '' : 's'} drawn · {scopeText}
          </p>
        </div>
      </div>
    </section>
  )
}
