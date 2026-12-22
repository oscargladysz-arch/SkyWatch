import { Globe2, LoaderCircle, RotateCw } from 'lucide-react'
import { type ReactNode, Suspense, lazy, useCallback, useMemo, useRef, useState } from 'react'
import type { GlobeArc, SummaryBundle } from '../../types/bundles'
import { ErrorBoundary } from '../../components/ErrorBoundary'
import { DeltaPill } from '../../components/ui'
import { type ColorMode, activeTripTypes, tripColor } from '../../lib/deals'
import { formatAge, formatUsd, plural } from '../../lib/format'
import { type PointView, type TripFilter, arcsByCity, isTripFilter, pointView, selectArcs } from '../../lib/globeData'
import { useElementSize, useNow, usePrefersReducedMotion, useStoredState } from '../../lib/hooks'
import { hasWebGL } from '../../lib/webgl'
import type { ArcDatum, CityDatum, FlyTarget, HomeDatum, PointDatum } from './DealGlobe'
import { AutoRotateSwitch, ColorLegend, DealSlider, ModeToggle, TripTypePills } from './GlobeControls'
import { type TooltipContext, arcTooltip, homeTooltip, pointTooltip } from './tooltips'

// Code-split: three.js + globe.gl + country shapes load only when the globe can render.
const DealGlobe = lazy(() => import('./DealGlobe'))

const isColorMode = (v: unknown): v is ColorMode => v === 'deal' || v === 'preview'
const isBool = (v: unknown): v is boolean => typeof v === 'boolean'
const hasDealScore = (a: GlobeArc): boolean => a.status === 'VERIFIED' && a.scores.deal_score !== null

/** The ages of the prices count from a clock that ticks once a minute. */
const CLOCK_MS = 60_000

interface GlobeSectionProps {
  summary: SummaryBundle
  selectedNation: string | null
  selectedCity: string | null
  onSelectCity: (iso2: string, city: string) => void
}

/**
 * The five VERIFIED arcs with the highest deal score. The score stops at 100, so ties go to the larger drop,
 * then to the lower price, then to array order (stable sort).
 */
function bestDeals(arcs: readonly GlobeArc[]): GlobeArc[] {
  return arcs
    .filter(hasDealScore)
    .sort(
      (a, b) =>
        (b.scores.deal_score ?? 0) - (a.scores.deal_score ?? 0) ||
        (b.scores.drop_pct ?? 0) - (a.scores.drop_pct ?? 0) ||
        a.price_usd - b.price_usd,
    )
    .slice(0, 5)
}

interface BestDealsProps {
  deals: readonly GlobeArc[]
  /** Why the list is empty: no trip has a deal score, none of the shown trip type has one, or the slider hides them. */
  empty: 'no-scores' | 'no-scores-of-type' | 'slider'
  tripLabel: string | null
  requiredDays: number
  minDrop: number
  onShowAllPrices: () => void
}

function BestDeals({ deals, empty, tripLabel, requiredDays, minDrop, onShowAllPrices }: BestDealsProps) {
  const nowMs = useNow(CLOCK_MS)
  const ofType = tripLabel === null ? 'No trip' : `No trip of the type "${tripLabel}"`
  const howLong = `A trip gets one once SkyWatch has its price from ${plural(requiredDays, 'earlier day')}.`
  return (
    <div className="flex min-h-0 flex-col">
      <h2 className="mb-1 text-2xs font-bold text-ink-2">Best deals</h2>
      {deals.length === 0 && empty === 'slider' ? (
        <div className="space-y-1.5 text-xs text-ink-3">
          <p>{`${ofType} is at least ${minDrop}% below its usual price.`}</p>
          <button type="button" onClick={onShowAllPrices} className="rounded border border-line-strong px-2 py-1 text-ink hover:border-ink-3">
            Show all prices
          </button>
        </div>
      ) : deals.length === 0 ? (
        <p className="text-xs text-ink-3">{empty === 'no-scores' ? `No deal scores yet. ${howLong}` : `${ofType} has a deal score yet. ${howLong}`}</p>
      ) : (
        // A scrolling list cuts off what sticks out of it. The padding makes room for the focus rings, and the margin takes that room back.
        <ol className="-m-1 min-h-0 scroll-p-1 divide-y divide-line/70 overflow-y-auto p-1">
          {deals.map((a) => (
            <li key={a.key}>
              <a
                href={`#nation/${a.iso2}/${a.city}`}
                className="flex flex-wrap items-baseline gap-x-2 gap-y-0.5 py-1.5 text-xs hover:text-select"
              >
                <span className="min-w-0 flex-1 truncate text-ink">
                  {a.city_name}, <span className="text-ink-2">{a.nation}</span>
                </span>
                <span className="num text-ink">{formatUsd(a.price_usd)}</span>
                <span className="flex w-full items-start justify-between gap-2">
                  <span className="min-w-0 text-2xs text-ink-3">
                    {a.label} · <span className="whitespace-nowrap">checked {formatAge(a.observed_at, nowMs)}</span>
                  </span>
                  <span className="shrink-0">
                    <DeltaPill dropPct={a.scores.drop_pct ?? 0} color={tripColor(a, 'deal')} />
                  </span>
                </span>
              </a>
            </li>
          ))}
        </ol>
      )}
    </div>
  )
}

function GlobeFallback({ title, detail, children, onRetry }: { title: string; detail: string; children: ReactNode; onRetry?: () => void }) {
  // The controls lie over the top and the bottom of this box, in more rows the narrower it is.
  return (
    <div className="@container absolute inset-0">
      <div className="absolute inset-0 grid place-items-center overflow-y-auto px-6 pt-40 pb-44 @3xl:pt-20 @3xl:pb-28" data-testid="deal-globe-fallback">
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
          <div className="rounded-md border border-line bg-panel/80 p-3">{children}</div>
        </div>
      </div>
    </div>
  )
}

export function GlobeSection({ summary, selectedNation, selectedCity, onSelectCity }: GlobeSectionProps) {
  const [storedTrip, setTrip] = useStoredState<TripFilter>('skywatch.globe.trip', 'all', isTripFilter)
  const [mode, setMode] = useStoredState<ColorMode>('skywatch.globe.colorMode', 'deal', isColorMode)
  // Not stored: a kept value would open the page on an empty globe whenever no trip is that far below usual.
  const [minDrop, setMinDrop] = useState(0)
  const [autoRotate, setAutoRotate] = useStoredState<boolean>('skywatch.globe.autoRotate', true, isBool)
  const [hoverCity, setHoverCity] = useState<string | null>(null)
  const reducedMotion = usePrefersReducedMotion()
  const webgl = useMemo(() => hasWebGL(), [])
  const frameRef = useRef<HTMLDivElement>(null)
  const size = useElementSize(frameRef)
  const clearTimer = useRef<number | undefined>(undefined)
  const requiredDays = summary.settings.min_baseline_days

  // ---- trip types with an active slot; a stored type without one shows all trips
  const tripTypes = useMemo(() => activeTripTypes(summary.calendar), [summary])
  const trip: TripFilter = storedTrip !== 'all' && tripTypes.some((t) => t.trip === storedTrip) ? storedTrip : 'all'
  const tripLabel = trip === 'all' ? null : (tripTypes.find((t) => t.trip === trip)?.label ?? trip)

  // ---- stable per-export data
  const byCity = useMemo(() => arcsByCity(summary.globe.arcs), [summary])
  const cityIndex = useMemo(() => new Map(summary.globe.points.map((p) => [p.city, p])), [summary])
  const home = useMemo<HomeDatum>(() => ({ kind: 'home', lat: summary.home.lat, lon: summary.home.lon }), [summary])
  const cities = useMemo<CityDatum[]>(() => summary.globe.points.map((p) => ({ kind: 'city', point: p })), [summary])
  const arcData = useMemo(() => {
    const m = new Map<string, ArcDatum>()
    for (const a of summary.globe.arcs) {
      const p = cityIndex.get(a.city)
      if (p) m.set(a.key, { arc: a, startLat: summary.home.lat, startLng: summary.home.lon, endLat: p.lat, endLng: p.lon })
    }
    return m
  }, [summary, cityIndex])

  // ---- what the filters draw
  const visibleArcs = useMemo(
    () => selectArcs(summary.globe.arcs, { trip, minDrop }).map((a) => arcData.get(a.key)).filter((d): d is ArcDatum => d !== undefined),
    [summary, trip, minDrop, arcData],
  )
  const deals = useMemo(() => bestDeals(visibleArcs.map((d) => d.arc)), [visibleArcs])
  const emptyDeals = useMemo((): BestDealsProps['empty'] => {
    if (selectArcs(summary.globe.arcs, { trip, minDrop: 0 }).some(hasDealScore)) return 'slider'
    return summary.globe.arcs.some(hasDealScore) ? 'no-scores-of-type' : 'no-scores'
  }, [summary, trip])
  const pointViews = useMemo(() => {
    const m = new Map<string, PointView>()
    for (const p of summary.globe.points) m.set(p.city, pointView(p, byCity.get(p.city), trip, mode))
    return m
  }, [summary, byCity, trip, mode])

  // ---- camera target (selected city, else nation centroid)
  const selected = selectedCity ? cityIndex.get(selectedCity) : undefined
  const nationCentroid = selectedNation ? summary.nations.find((n) => n.iso2 === selectedNation)?.centroid : undefined
  const flyTo = useMemo<FlyTarget | null>(() => {
    if (selected) return { lat: selected.lat, lng: selected.lon, altitude: 1.55 }
    if (nationCentroid) return { lat: nationCentroid.lat, lng: nationCentroid.lon, altitude: 1.75 }
    return null
  }, [selected, nationCentroid])

  // ---- hover (short grace period so moving between an arc and its dot doesn't flicker)
  const focusCity = hoverCity ?? selectedCity
  const onHoverCity = useCallback((city: string | null) => {
    window.clearTimeout(clearTimer.current)
    if (city) setHoverCity(city)
    else clearTimer.current = window.setTimeout(() => setHoverCity(null), 140)
  }, [])

  // ---- tooltips (the age of a price is measured when the tooltip opens)
  const tipContext = useCallback((): TooltipContext => ({ mode, requiredDays, nowMs: Date.now() }), [mode, requiredDays])
  const arcTip = useCallback((d: ArcDatum) => arcTooltip(d.arc, tipContext()), [tipContext])
  const pointTip = useCallback(
    (d: PointDatum) => {
      if (d.kind === 'home') return homeTooltip(summary.origins)
      // The point stands for the trip of its view, whatever the deal slider hides.
      const view = pointViews.get(d.point.city)
      const tooFar = view?.kind === 'not-eligible' ? tripLabel : null
      return pointTooltip(d.point, view?.trip ?? null, tooFar, tipContext())
    },
    [summary, pointViews, tripLabel, tipContext],
  )

  const drawn = visibleArcs.length
  const caption = `${plural(drawn, 'trip')} drawn · ${tripLabel ?? 'best trip per city'}`
  const globeLabel = `Deal globe: ${plural(drawn, 'trip')} with a price, drawn from home to ${drawn === 1 ? 'its city' : 'their cities'}`
  const bestDealsList = (
    <BestDeals
      deals={deals}
      empty={emptyDeals}
      tripLabel={tripLabel}
      requiredDays={requiredDays}
      minDrop={minDrop}
      onShowAllPrices={() => setMinDrop(0)}
    />
  )

  return (
    <section aria-label="3D deal globe" className="relative min-h-[24rem] flex-1 overflow-hidden bg-[radial-gradient(ellipse_at_60%_45%,#0b1526_0%,#060a12_70%)]">
      <div ref={frameRef} className="absolute inset-0">
        {!webgl ? (
          <GlobeFallback
            title="3D globe unavailable"
            detail="This browser has WebGL turned off or unsupported, so the globe cannot render. Every nation and trip is still in the directory and on the nation pages."
          >
            {bestDealsList}
          </GlobeFallback>
        ) : (
          <ErrorBoundary
            fallback={() => (
              <GlobeFallback
                title="The 3D globe stopped"
                detail="The globe failed to load or lost its WebGL context. The directory and the nation pages keep working."
                onRetry={() => window.location.reload()}
              >
                {bestDealsList}
              </GlobeFallback>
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
                <div role="img" aria-label={globeLabel}>
                  <DealGlobe
                    width={size.width}
                    height={size.height}
                    home={home}
                    cities={cities}
                    arcs={visibleArcs}
                    pointViews={pointViews}
                    mode={mode}
                    focusCity={focusCity}
                    selectedCity={selectedCity}
                    selectedNation={selectedNation}
                    flyTo={flyTo}
                    autoRotate={autoRotate && !selectedNation}
                    reducedMotion={reducedMotion}
                    arcTooltip={arcTip}
                    pointTooltip={pointTip}
                    onHoverCity={onHoverCity}
                    onSelectCity={onSelectCity}
                  />
                </div>
              )}
            </Suspense>
            {/* 9rem: the 4rem above the box and 5rem for the deal filter below it. In a low window the list scrolls. */}
            {!selectedNation && (
              <div className="glass absolute top-16 right-3 z-10 hidden max-h-[calc(100%-9rem)] w-72 flex-col rounded-md px-3 py-2.5 lg:flex">{bestDealsList}</div>
            )}
          </ErrorBoundary>
        )}
      </div>

      {/* Controls float over the globe; the empty band between them passes pointer events through. */}
      <div className="pointer-events-none absolute inset-x-0 top-0 z-10 flex flex-wrap items-start justify-between gap-2 p-3">
        <div className="glass pointer-events-auto rounded-full p-1">
          <TripTypePills tripTypes={tripTypes} value={trip} onChange={setTrip} />
        </div>
        <div className="glass pointer-events-auto flex flex-wrap items-center gap-1.5 rounded-full p-1">
          <ModeToggle value={mode} onChange={setMode} />
          <AutoRotateSwitch checked={autoRotate && !reducedMotion} onChange={setAutoRotate} disabled={reducedMotion} />
        </div>
      </div>
      <div className="pointer-events-none absolute inset-x-0 bottom-0 z-10 flex flex-wrap items-end justify-between gap-2 p-3">
        <div className="glass pointer-events-auto rounded-md px-3 py-2.5">
          <ColorLegend mode={mode} clampPct={summary.settings.clamp_pct} />
        </div>
        <div className="glass pointer-events-auto max-w-full space-y-1 rounded-md px-3 py-2.5">
          <DealSlider value={minDrop} onChange={setMinDrop} />
          <p className="num text-2xs text-ink-3" aria-live="polite">
            {caption}
          </p>
        </div>
      </div>
    </section>
  )
}
