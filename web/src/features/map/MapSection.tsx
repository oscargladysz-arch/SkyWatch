/** The map of the deal map view: the range map or the globe, and the notes beside it (ARCHITECTURE.md §10.5). */
import { type ReactNode, Suspense, lazy, useCallback, useMemo, useRef, useState } from 'react'
import type { GlobeArc, SummaryBundle } from '../../types/bundles'
import { ErrorBoundary } from '../../components/ErrorBoundary'
import { Choice, Spinner, Switch } from '../../components/ui'
import { type ColorMode, activeTripTypes } from '../../lib/deals'
import { plural } from '../../lib/format'
import { type PointView, type TripFilter, arcsByCity, pointView, selectArcs } from '../../lib/globeData'
import { useElementSize, useNow, usePrefersReducedMotion, useStoredState } from '../../lib/hooks'
import { hasWebGL } from '../../lib/webgl'
import { BestDeals, type BestDealsProps, ColorKey, DealFilter } from './MapNotes'
import { CityTip, HomeTip, MapTip, type PointerSpot } from './MapTip'
import { RangeMap } from './RangeMap'
import type { MapTarget } from './geometry'

// Code-split: three.js and globe.gl load only when someone chooses the globe.
const DealGlobe = lazy(() => import('../globe/DealGlobe'))

type MapView = 'range' | 'globe'

const isMapView = (v: unknown): v is MapView => v === 'range' || v === 'globe'
const isColorMode = (v: unknown): v is ColorMode => v === 'deal' || v === 'preview'
const isBool = (v: unknown): v is boolean => typeof v === 'boolean'
const hasDealScore = (a: GlobeArc): boolean => a.status === 'VERIFIED' && a.scores.deal_score !== null

/** The ages of the prices count from a clock that ticks once a minute. */
const CLOCK_MS = 60_000
/** The size of the map until it is measured. */
const DEFAULT_SIZE = 676
const VIEWS: ReadonlyArray<{ value: MapView; label: string }> = [
  { value: 'range', label: 'Range map' },
  { value: 'globe', label: 'Globe' },
]

interface MapSectionProps {
  summary: SummaryBundle
  /** All trips, or a trip type with an active slot. */
  trip: TripFilter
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

/** What stands in the place of the globe when it cannot be drawn. */
function GlobeMessage({ title, text, children }: { title: string; text: string; children: ReactNode }) {
  return (
    <div className="grid h-full place-items-center" data-testid="deal-globe-fallback">
      <div role="status" className="flex max-w-sm flex-col gap-2.5 rounded-md border border-line bg-hull p-5">
        <p className="text-lg font-bold">{title}</p>
        <p>{text}</p>
        <div className="flex flex-wrap gap-2">{children}</div>
      </div>
    </div>
  )
}

export function MapSection({ summary, trip, selectedNation, selectedCity, onSelectCity }: MapSectionProps) {
  const [view, setView] = useStoredState<MapView>('skywatch.map.view', 'range', isMapView)
  const [mode, setMode] = useStoredState<ColorMode>('skywatch.globe.colorMode', 'deal', isColorMode)
  const [autoRotate, setAutoRotate] = useStoredState<boolean>('skywatch.globe.autoRotate', true, isBool)
  // Not stored: a kept value would open the page on an empty map whenever no trip is that far below usual.
  const [minDrop, setMinDrop] = useState(0)
  const [hover, setHover] = useState<MapTarget | null>(null)
  const reducedMotion = usePrefersReducedMotion()
  const nowMs = useNow(CLOCK_MS)
  const frameRef = useRef<HTMLDivElement>(null)
  const pointer = useRef<PointerSpot>({ x: 0, y: 0 })
  const size = useElementSize(frameRef).width || DEFAULT_SIZE
  const webgl = useMemo(() => view === 'range' || hasWebGL(), [view])
  // The globe stands still while a nation is open, so the switch would do nothing.
  const canTurn = view === 'globe' && webgl && selectedNation === null

  const { points, arcs } = summary.globe
  const requiredDays = summary.settings.min_baseline_days
  const tripTypes = useMemo(() => activeTripTypes(summary.calendar), [summary])
  const tripLabel = trip === 'all' ? null : (tripTypes.find((t) => t.trip === trip)?.label ?? trip)

  // ---- what the filters draw
  const drawn = useMemo(() => selectArcs(arcs, { trip, minDrop }), [arcs, trip, minDrop])
  const deals = useMemo(() => bestDeals(drawn), [drawn])
  const topCities = useMemo(() => deals.map((a) => a.city), [deals])
  const emptyDeals = useMemo((): BestDealsProps['empty'] => {
    if (selectArcs(arcs, { trip, minDrop: 0 }).some(hasDealScore)) return 'slider'
    return arcs.some(hasDealScore) ? 'no-scores-of-type' : 'no-scores'
  }, [arcs, trip])
  const pointViews = useMemo(() => {
    const byCity = arcsByCity(arcs)
    return new Map<string, PointView>(points.map((p) => [p.city, pointView(p, byCity.get(p.city), trip, mode)]))
  }, [arcs, points, trip, mode])

  /** Keeps the state, and so the drawing, while the pointer stays on the same thing. */
  const onHover = useCallback(
    (next: MapTarget | null) =>
      setHover((prev) => (prev?.kind === next?.kind && (prev?.kind !== 'city' || (next?.kind === 'city' && prev.city === next.city)) ? prev : next)),
    [],
  )
  const hoverCity = hover?.kind === 'city' ? hover.city : null
  const hoverPoint = hoverCity === null ? undefined : points.find((p) => p.city === hoverCity)
  const hoverView = hoverCity === null ? undefined : pointViews.get(hoverCity)

  const showRangeMap = () => setView('range')
  const count = plural(drawn.length, 'trip')
  const drawing = `${view === 'range' ? 'Range map' : 'Globe'}: ${count} with a price, drawn from home to ${drawn.length === 1 ? 'its city' : 'their cities'}`
  const shared = { points, arcs: drawn, pointViews, topCities, mode, selectedNation, selectedCity, hoverCity, onHover, onSelectCity }

  return (
    <section aria-label="Deal map" data-nation-open={selectedNation === null ? undefined : ''} className="map-area min-h-0 min-w-0">
      <div
        ref={frameRef}
        className="map-frame"
        onPointerMove={(e) => {
          pointer.current = { x: e.clientX, y: e.clientY }
        }}
      >
        {view === 'range' ? (
          <div role="img" aria-label={drawing} className="contents">
            <RangeMap {...shared} size={size} home={summary.home} tripTypes={tripTypes} />
          </div>
        ) : !webgl ? (
          <GlobeMessage title="The globe needs WebGL" text="This browser has WebGL turned off or unsupported. The range map shows the same trips.">
            <button type="button" className="btn" onClick={showRangeMap}>
              Show the range map
            </button>
          </GlobeMessage>
        ) : (
          <ErrorBoundary
            fallback={() => (
              <GlobeMessage
                title="The globe stopped"
                text="It failed to load or lost its WebGL context. The range map, the list and the nation pages keep working."
              >
                <button type="button" className="btn" onClick={() => window.location.reload()}>
                  Try the globe again
                </button>
                <button type="button" className="btn" onClick={showRangeMap}>
                  Show the range map
                </button>
              </GlobeMessage>
            )}
          >
            <Suspense
              fallback={
                <p role="status" className="grid h-full place-items-center">
                  <span className="flex items-center gap-2.5">
                    <Spinner /> Loading the globe…
                  </span>
                </p>
              }
            >
              <div role="img" aria-label={drawing} className="contents">
                <DealGlobe
                  {...shared}
                  size={size}
                  home={summary.home}
                  tripTypes={tripTypes}
                  nations={summary.nations}
                  autoRotate={autoRotate && selectedNation === null}
                  reducedMotion={reducedMotion}
                />
              </div>
            </Suspense>
          </ErrorBoundary>
        )}
        {hover?.kind === 'home' && (
          <MapTip frame={frameRef} pointer={pointer}>
            <HomeTip origins={summary.origins} />
          </MapTip>
        )}
        {hoverPoint && hoverView && (
          <MapTip frame={frameRef} pointer={pointer}>
            {/* The point stands for the trip of its view, whatever the deal slider hides. */}
            <CityTip
              point={hoverPoint}
              trip={hoverView.trip}
              tooFarFor={hoverView.kind === 'not-eligible' ? tripLabel : null}
              mode={mode}
              requiredDays={requiredDays}
              nowMs={nowMs}
            />
          </MapTip>
        )}
      </div>

      <div className="map-notes">
        {selectedNation === null && (
          <BestDeals
            deals={deals}
            empty={emptyDeals}
            tripLabel={tripLabel}
            requiredDays={requiredDays}
            minDrop={minDrop}
            nowMs={nowMs}
            onShowAllPrices={() => setMinDrop(0)}
          />
        )}
        <ColorKey mode={mode} clampPct={summary.settings.clamp_pct} onChange={setMode} />
        <DealFilter value={minDrop} onChange={setMinDrop} />
        <div className="note-view flex flex-wrap items-center justify-between gap-x-3 gap-y-1">
          <Choice label="Map view" value={view} options={VIEWS} onChange={setView} />
          {canTurn && <Switch label="Auto-rotate" checked={autoRotate && !reducedMotion} onChange={setAutoRotate} disabled={reducedMotion} />}
          {canTurn && reducedMotion && (
            <p className="w-full text-xs text-ink-2">Auto-rotate is off while reduced motion is requested.</p>
          )}
        </div>
        {selectedNation === null && (
          <p className="note-count text-xs text-ink-2" aria-live="polite">
            {`${count} drawn, ${tripLabel === null ? 'the best trip per city' : tripLabel.charAt(0).toLowerCase() + tripLabel.slice(1)}. Select a route or a city to open its nation.`}
          </p>
        )}
      </div>
    </section>
  )
}
