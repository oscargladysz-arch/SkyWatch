/**
 * The globe, the second view of the deal map (lazy chunk: three.js + globe.gl). It draws the trips of the range map.
 * Data objects are kept referentially stable so three-globe only diffs what changed; colors and emphasis flow through
 * accessors.
 */
import { useEffect, useMemo, useRef, useState } from 'react'
import Globe, { type GlobeMethods } from 'react-globe.gl'
import { CanvasTexture, MeshBasicMaterial, SRGBColorSpace } from 'three'
import type { GlobeArc, GlobePoint, LatLon, NationSummary, TripTypeInfo } from '../../types/bundles'
import { withAlpha } from '../../lib/colors'
import type { ColorMode } from '../../lib/deals'
import { type CityName, type PointView, arcGradient, namedCities } from '../../lib/globeData'
import type { MapTarget } from '../map/geometry'
import { countryShape } from '../map/world'
import { apart, routeHeight } from './space'
import { GLOBE_COLORS, drawGlobeTexture } from './texture'

export interface DealGlobeProps {
  size: number
  home: LatLon
  tripTypes: readonly TripTypeInfo[]
  nations: readonly NationSummary[]
  points: readonly GlobePoint[]
  /** The drawn trips, one per city. */
  arcs: readonly GlobeArc[]
  pointViews: ReadonlyMap<string, PointView>
  /** The cities of the best deals, the best first: thicker routes, larger dots and names. */
  topCities: readonly string[]
  mode: ColorMode
  selectedNation: string | null
  selectedCity: string | null
  hoverCity: string | null
  onHover: (target: MapTarget | null) => void
  onSelectCity: (iso2: string, city: string) => void
  autoRotate: boolean
  reducedMotion: boolean
}

const HOME_VIEW = { lat: 31, lon: -42, altitude: 1.55 }
const CITY_ALTITUDE = 1.35
const NATION_ALTITUDE = 1.5
/** Between a route and its city the pointer is on nothing for a moment: the tooltip waits this long before it goes. */
const HOVER_GRACE_MS = 140
// A city beyond the reach of the trip type: a faint fill (still hoverable) inside a thin ring.
const HOLLOW_RADIUS_DEG = 0.24
const HOLLOW_SEGMENTS = 16

interface RingDatum extends LatLon {
  color: string
  maxRadius: number
  speed: number
  period: number
}
interface HollowDatum {
  city: string
  points: Array<[number, number]>
}

/** A closed ring of [lat, lng] points around a city, widened in longitude so it stays round. */
function hollowRing({ lat, lon }: LatLon): Array<[number, number]> {
  const stretch = 1 / Math.max(Math.cos((lat * Math.PI) / 180), 0.2)
  return Array.from({ length: HOLLOW_SEGMENTS + 1 }, (_, i) => {
    const a = (2 * Math.PI * i) / HOLLOW_SEGMENTS
    return [lat + HOLLOW_RADIUS_DEG * Math.sin(a), lon + HOLLOW_RADIUS_DEG * stretch * Math.cos(a)]
  })
}

// Static accessors live at module scope so their identity never changes between renders. A point is a city or home.
const cityOf = (d: object): GlobePoint | null => ('city' in d ? (d as GlobePoint) : null)
const pointAltitude = (d: object) => (cityOf(d) ? 0.007 : 0.02)
const ringColor = (d: object) => (t: number) => withAlpha((d as RingDatum).color, Math.max(0, 1 - t) * 0.85)
const hollowColor = () => 'rgba(255,255,255,0.6)'
const SELECTED_ROUTE = [GLOBE_COLORS.route, GLOBE_COLORS.route]
const polygonCapColor = () => withAlpha(GLOBE_COLORS.route, 0.35)
const polygonSideColor = () => 'rgba(0,0,0,0)'
const polygonStrokeColor = () => GLOBE_COLORS.route

/** The side of its dot a name stands on: left of a city east of the middle of the view, where the edge would cut it off. */
const nameSide = (lon: number, viewLon: number) => (Math.sin(((lon - viewLon) * Math.PI) / 180) > 0.3 ? 'left' : 'right')

export default function DealGlobe(props: DealGlobeProps) {
  const { size, home, tripTypes, nations, points, arcs, pointViews, topCities, mode, selectedNation, selectedCity, hoverCity, onHover, onSelectCity, autoRotate, reducedMotion } = props
  const focusCity = hoverCity ?? selectedCity
  const globeRef = useRef<GlobeMethods | undefined>(undefined)
  const [ready, setReady] = useState(false)
  const [pointerInside, setPointerInside] = useState(false)
  const [lost, setLost] = useState(false)
  useEffect(() => {
    const canvas = globeRef.current?.renderer().domElement
    const onLost = () => setLost(true)
    canvas?.addEventListener('webglcontextlost', onLost)
    return () => canvas?.removeEventListener('webglcontextlost', onLost)
  }, [ready])
  // The boundary around the globe shows its text and the buttons.
  if (lost) throw new Error('The globe lost its WebGL context')

  const material = useMemo(() => {
    const canvas = drawGlobeTexture(home, tripTypes)
    const map = canvas ? new CanvasTexture(canvas) : null
    if (map) {
      map.colorSpace = SRGBColorSpace
      map.anisotropy = 4
    }
    return new MeshBasicMaterial({ map, color: map ? 0xffffff : GLOBE_COLORS.break_11 })
  }, [home, tripTypes])
  useEffect(
    () => () => {
      material.map?.dispose()
      material.dispose()
    },
    [material],
  )

  const pointsData = useMemo<object[]>(() => [home, ...points], [home, points])
  const cities = useMemo(() => new Map(points.map((p) => [p.city, p])), [points])
  const arcEnd = useMemo(
    () => ({
      lat: (d: object) => cities.get((d as GlobeArc).city)?.lat ?? home.lat,
      lon: (d: object) => cities.get((d as GlobeArc).city)?.lon ?? home.lon,
      height: (d: object) => routeHeight(home, cities.get((d as GlobeArc).city) ?? home),
    }),
    [cities, home],
  )

  // One slow ring at home, plus a quicker ping at the selected city; none under reduced motion.
  const rings = useMemo<RingDatum[]>(() => {
    if (reducedMotion) return []
    const out: RingDatum[] = [{ lat: home.lat, lon: home.lon, color: '#FFFFFF', maxRadius: 3, speed: 0.6, period: 2600 }]
    const sel = selectedCity === null ? undefined : cities.get(selectedCity)
    if (sel) out.push({ lat: sel.lat, lon: sel.lon, color: GLOBE_COLORS.route, maxRadius: 3.2, speed: 1.8, period: 1300 })
    return out
  }, [home, cities, selectedCity, reducedMotion])

  const hollows = useMemo<HollowDatum[]>(
    () => points.filter((p) => pointViews.get(p.city)?.kind === 'not-eligible').map((p) => ({ city: p.city, points: hollowRing(p) })),
    [points, pointViews],
  )

  const polygons = useMemo(() => {
    const shape = countryShape(selectedNation)
    return shape ? [shape] : []
  }, [selectedNation])

  const isSelected = useMemo(
    () => (p: { city: string; iso2: string }) => (selectedCity !== null ? p.city === selectedCity : p.iso2 === selectedNation),
    [selectedCity, selectedNation],
  )
  const emphasisOf = useMemo(() => {
    return (a: GlobeArc): 'normal' | 'focus' | 'dim' => {
      if (focusCity) return a.city === focusCity ? 'focus' : 'dim'
      if (selectedNation) return a.iso2 === selectedNation ? 'focus' : 'dim'
      return 'normal'
    }
  }, [focusCity, selectedNation])

  const top = useMemo(() => new Set(selectedNation === null ? topCities : []), [selectedNation, topCities])
  const names = useMemo(
    () => apart(namedCities(points, pointViews, { selectedNation, selectedCity, topCities })),
    [points, pointViews, selectedNation, selectedCity, topCities],
  )

  const viewLon = useRef(HOME_VIEW.lon)
  const nameEls = useRef(new Map<string, { lon: number; el: HTMLElement }>())
  const naming = useMemo(
    () => ({
      /** The name of a city, beside its dot. globe.gl puts the middle of the element on the city and hides it behind the globe. */
      element: (d: object) => {
        const { city, lon, text } = d as CityName
        const place = document.createElement('div')
        const el = document.createElement('span')
        el.className =
          'absolute -translate-y-1/2 rounded-[3px] bg-ink px-1.25 py-px text-xs font-bold whitespace-nowrap text-white data-[side=left]:right-2.5 data-[side=right]:left-2.5'
        el.textContent = text
        el.dataset.side = nameSide(lon, viewLon.current)
        place.append(el)
        nameEls.current.set(city, { lon, el })
        return place
      },
      turn: ({ lng }: { lng: number }) => {
        viewLon.current = lng
        for (const { lon, el } of nameEls.current.values()) el.dataset.side = nameSide(lon, lng)
      },
    }),
    [],
  )

  // ---- accessors (identity changes only when their inputs change)
  const arcColor = useMemo(
    () => (d: object) => {
      const a = d as GlobeArc
      return isSelected(a) ? SELECTED_ROUTE : arcGradient(a, mode, focusCity === null && top.has(a.city) ? 'focus' : emphasisOf(a))
    },
    [mode, emphasisOf, isSelected, focusCity, top],
  )
  // Other arcs are 1px GL lines (null stroke); the ones in focus and those of the best deals are tubes.
  const arcStroke = useMemo(
    () => (d: object) => (emphasisOf(d as GlobeArc) === 'focus' ? 0.5 : top.has((d as GlobeArc).city) ? 0.35 : null),
    [emphasisOf, top],
  )
  // Only the route of the focused city runs.
  const dash = useMemo(() => {
    const animated = (d: object) => !reducedMotion && focusCity !== null && (d as GlobeArc).city === focusCity
    return {
      length: (d: object) => (animated(d) ? 0.32 : 1),
      gap: (d: object) => (animated(d) ? 0.1 : 0),
      time: (d: object) => (animated(d) ? 2400 : 0),
    }
  }, [focusCity, reducedMotion])

  const grace = useRef<number | undefined>(undefined)
  useEffect(() => () => window.clearTimeout(grace.current), [])
  const handlers = useMemo(() => {
    const hover = (target: MapTarget | null) => {
      window.clearTimeout(grace.current)
      if (target === null) grace.current = window.setTimeout(() => onHover(null), HOVER_GRACE_MS)
      else onHover(target)
    }
    return {
      arcHover: (d: object | null) => hover(d ? { kind: 'city', city: (d as GlobeArc).city } : null),
      arcClick: (d: object) => onSelectCity((d as GlobeArc).iso2, (d as GlobeArc).city),
      pointHover: (d: object | null) => {
        const p = d && cityOf(d)
        hover(p ? { kind: 'city', city: p.city } : d ? { kind: 'home' } : null)
      },
      pointClick: (d: object) => {
        const p = cityOf(d)
        if (p) onSelectCity(p.iso2, p.city)
      },
    }
  }, [onHover, onSelectCity])

  const pointColor = useMemo(
    () => (d: object) => {
      const p = cityOf(d)
      if (!p) return '#FFFFFF'
      if (isSelected(p)) return GLOBE_COLORS.route
      const v = pointViews.get(p.city)
      if (v?.kind === 'not-eligible') return 'rgba(255,255,255,0.12)'
      const dimmed = focusCity ? p.city !== focusCity : selectedNation !== null && p.iso2 !== selectedNation
      if (v?.kind !== 'priced') return withAlpha(GLOBE_COLORS.noPrice, dimmed ? 0.4 : 0.75)
      return dimmed ? withAlpha(v.color, 0.45) : v.color
    },
    [pointViews, isSelected, focusCity, selectedNation],
  )
  const pointRadius = useMemo(
    () => (d: object) => {
      const p = cityOf(d)
      if (!p) return 0.5
      if (isSelected(p) || p.city === focusCity) return 0.8
      if (top.has(p.city)) return 0.65
      const kind = pointViews.get(p.city)?.kind
      return kind === 'priced' ? 0.4 : kind === 'no-price' ? 0.3 : 0.25
    },
    [pointViews, isSelected, focusCity, top],
  )

  // ---- camera: fly only when the coordinates change (not on every data refresh).
  const target = (selectedCity === null ? undefined : cities.get(selectedCity)) ?? nations.find((n) => n.iso2 === selectedNation)?.centroid ?? HOME_VIEW
  const { lat, lon } = target
  const altitude = target === HOME_VIEW ? HOME_VIEW.altitude : selectedCity === null ? NATION_ALTITUDE : CITY_ALTITUDE
  useEffect(() => {
    const g = globeRef.current
    if (!g || !ready) return
    g.pointOfView({ lat, lng: lon, altitude }, reducedMotion ? 0 : 1200)
  }, [lat, lon, altitude, ready, reducedMotion])

  useEffect(() => {
    const controls = globeRef.current?.controls()
    if (!controls) return
    controls.autoRotate = autoRotate && !pointerInside && !reducedMotion
    controls.autoRotateSpeed = 0.32
    controls.minDistance = 125
    controls.maxDistance = 520
  }, [autoRotate, pointerInside, reducedMotion, ready])

  return (
    <div
      className="absolute inset-0"
      data-testid="deal-globe"
      onPointerEnter={() => setPointerInside(true)}
      onPointerLeave={() => {
        setPointerInside(false)
        window.clearTimeout(grace.current)
        onHover(null)
      }}
    >
      <Globe
        ref={globeRef}
        width={size}
        height={size}
        rendererConfig={{ antialias: true, alpha: true, powerPreference: 'high-performance' }}
        animateIn={false}
        backgroundColor="rgba(0,0,0,0)"
        globeMaterial={material}
        showAtmosphere={false}
        onGlobeReady={() => setReady(true)}
        onZoom={naming.turn}
        // arcs: home to the city of each drawn trip
        arcsData={arcs as object[]}
        arcStartLat={home.lat}
        arcStartLng={home.lon}
        arcEndLat={arcEnd.lat}
        arcEndLng={arcEnd.lon}
        arcColor={arcColor}
        arcStroke={arcStroke}
        arcAltitude={arcEnd.height}
        arcCurveResolution={48}
        arcCircularResolution={4}
        arcDashLength={dash.length}
        arcDashGap={dash.gap}
        arcDashAnimateTime={dash.time}
        arcsTransitionDuration={0}
        onArcHover={handlers.arcHover}
        onArcClick={handlers.arcClick}
        // points: home and one per watched city
        pointsData={pointsData}
        pointLat="lat"
        pointLng="lon"
        pointColor={pointColor}
        pointRadius={pointRadius}
        pointAltitude={pointAltitude}
        pointResolution={10}
        pointsTransitionDuration={0}
        onPointHover={handlers.pointHover}
        onPointClick={handlers.pointClick}
        // outlines of the cities beyond the reach of the trip type
        pathsData={hollows}
        pathPoints="points"
        pathPointAlt={0.002}
        pathColor={hollowColor}
        pathStroke={null}
        pathTransitionDuration={0}
        // home beacon and the ping of the selected city
        ringsData={rings}
        ringLat="lat"
        ringLng="lon"
        ringColor={ringColor}
        ringMaxRadius="maxRadius"
        ringPropagationSpeed="speed"
        ringRepeatPeriod="period"
        // names of the best deals or of the open nation
        htmlElementsData={names}
        htmlLat="lat"
        htmlLng="lon"
        htmlAltitude={0.01}
        htmlElement={naming.element}
        htmlTransitionDuration={0}
        // the open nation
        polygonsData={polygons}
        polygonCapColor={polygonCapColor}
        polygonSideColor={polygonSideColor}
        polygonStrokeColor={polygonStrokeColor}
        polygonAltitude={0.004}
        polygonsTransitionDuration={0}
      />
    </div>
  )
}
