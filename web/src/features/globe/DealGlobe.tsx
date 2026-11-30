/**
 * The 3D deal globe (lazy chunk: three.js + globe.gl + country shapes).
 * Data objects are kept referentially stable so three-globe only diffs what changed;
 * colors and emphasis flow through accessors.
 */
import { useEffect, useMemo, useRef, useState } from 'react'
import Globe, { type GlobeMethods } from 'react-globe.gl'
import { CanvasTexture, MeshBasicMaterial, SRGBColorSpace } from 'three'
import type { GlobeArc, GlobePoint, OriginCode, OriginInfo } from '../../types/bundles'
import { NO_DATA_COLOR, withAlpha } from '../../lib/colors'
import type { ColorMode } from '../../lib/deals'
import { type OriginFilter, type PointView, arcGradient } from '../../lib/globeData'
import { countryShape, drawGlobeTexture } from './geo'

export interface CityDatum {
  kind: 'city'
  point: GlobePoint
}
export interface HubDatum {
  kind: 'hub'
  origin: OriginInfo
}
export type PointDatum = CityDatum | HubDatum
export interface ArcDatum {
  arc: GlobeArc
  startLat: number
  startLng: number
  endLat: number
  endLng: number
}
export interface FlyTarget {
  lat: number
  lng: number
  altitude: number
}

export interface DealGlobeProps {
  width: number
  height: number
  hubs: readonly HubDatum[]
  cities: readonly CityDatum[]
  arcs: readonly ArcDatum[]
  pointViews: ReadonlyMap<string, PointView>
  mode: ColorMode
  /** Hovered or selected city: its arcs are emphasized and animated. */
  focusCity: string | null
  selectedCity: string | null
  selectedNation: string | null
  flyTo: FlyTarget | null
  originFilter: OriginFilter
  autoRotate: boolean
  reducedMotion: boolean
  arcTooltip: (d: ArcDatum) => string
  pointTooltip: (d: PointDatum) => string
  onHoverCity: (city: string | null) => void
  onSelectCity: (iso2: string, city: string) => void
  onSelectHub: (origin: OriginCode) => void
}

const HOME_VIEW: FlyTarget = { lat: 31, lng: -42, altitude: 2.35 }
const SELECT = '#E879F9'

// Static accessors live at module scope so their identity never changes between renders.
const pointLat = (d: object) => ((d as PointDatum).kind === 'hub' ? (d as HubDatum).origin.lat : (d as CityDatum).point.lat)
const pointLng = (d: object) => ((d as PointDatum).kind === 'hub' ? (d as HubDatum).origin.lon : (d as CityDatum).point.lon)
const pointAltitude = (d: object) => ((d as PointDatum).kind === 'hub' ? 0.02 : 0.007)
const ringColor = (d: object) => (t: number) => withAlpha((d as RingDatum).color, Math.max(0, 1 - t) * 0.85)
const polygonCapColor = () => withAlpha(SELECT, 0.08)
const polygonSideColor = () => 'rgba(0,0,0,0)'
const polygonStrokeColor = () => withAlpha(SELECT, 0.75)

interface RingDatum {
  lat: number
  lng: number
  color: string
  maxRadius: number
  speed: number
  period: number
}

export default function DealGlobe(props: DealGlobeProps) {
  const {
    width,
    height,
    hubs,
    cities,
    arcs,
    pointViews,
    mode,
    focusCity,
    selectedCity,
    selectedNation,
    flyTo,
    originFilter,
    autoRotate,
    reducedMotion,
    arcTooltip,
    pointTooltip,
    onHoverCity,
    onSelectCity,
    onSelectHub,
  } = props
  const globeRef = useRef<GlobeMethods | undefined>(undefined)
  const [ready, setReady] = useState(false)
  const [pointerInside, setPointerInside] = useState(false)

  // Dark instrument globe: unlit material + runtime-drawn land texture.
  const material = useMemo(() => {
    const canvas = drawGlobeTexture(2048)
    const map = canvas ? new CanvasTexture(canvas) : null
    if (map) {
      map.colorSpace = SRGBColorSpace
      map.anisotropy = 4
    }
    return new MeshBasicMaterial({ map, color: map ? 0xffffff : 0x0b1424 })
  }, [])
  useEffect(
    () => () => {
      material.map?.dispose()
      material.dispose()
    },
    [material],
  )

  const points = useMemo<PointDatum[]>(() => [...hubs, ...cities], [hubs, cities])

  const rings = useMemo<RingDatum[]>(() => {
    if (reducedMotion) return []
    const out: RingDatum[] = hubs
      .filter((h) => originFilter === 'ALL' || h.origin.iata === originFilter)
      .map((h) => ({
        lat: h.origin.lat,
        lng: h.origin.lon,
        color: originFilter === 'ALL' ? '#F8FAFC' : SELECT,
        maxRadius: 2.6,
        speed: 1.4,
        period: 1700,
      }))
    const sel = selectedCity ? cities.find((c) => c.point.city === selectedCity) : null
    if (sel) out.push({ lat: sel.point.lat, lng: sel.point.lon, color: SELECT, maxRadius: 3.2, speed: 1.8, period: 1300 })
    return out
  }, [hubs, cities, originFilter, selectedCity, reducedMotion])

  const polygons = useMemo(() => {
    const shape = countryShape(selectedNation)
    return shape ? [shape] : []
  }, [selectedNation])

  const emphasisOf = useMemo(() => {
    return (a: GlobeArc): 'normal' | 'focus' | 'dim' => {
      if (focusCity) return a.city === focusCity ? 'focus' : 'dim'
      if (selectedNation) return a.iso2 === selectedNation ? 'focus' : 'dim'
      return 'normal'
    }
  }, [focusCity, selectedNation])

  // ---- accessors (identity changes only when their inputs change)
  const arcColor = useMemo(() => (d: object) => arcGradient((d as ArcDatum).arc, mode, emphasisOf((d as ArcDatum).arc)), [mode, emphasisOf])
  const arcStroke = useMemo(
    () => (d: object) => {
      // Unfocused arcs are 1px GL lines (null stroke); the focused city's arcs become tubes.
      return emphasisOf((d as ArcDatum).arc) === 'focus' ? 0.5 : null
    },
    [emphasisOf],
  )
  // Only the focused city's arcs carry the traveling-dash animation.
  const dash = useMemo(() => {
    const animated = (d: object) => !reducedMotion && focusCity !== null && (d as ArcDatum).arc.city === focusCity
    return {
      length: (d: object) => (animated(d) ? 0.32 : 1),
      gap: (d: object) => (animated(d) ? 0.1 : 0),
      time: (d: object) => (animated(d) ? 2400 : 0),
    }
  }, [focusCity, reducedMotion])

  const labels = useMemo(
    () => ({
      arc: (d: object) => arcTooltip(d as ArcDatum),
      point: (d: object) => pointTooltip(d as PointDatum),
    }),
    [arcTooltip, pointTooltip],
  )

  const handlers = useMemo(
    () => ({
      arcHover: (d: object | null) => onHoverCity(d ? (d as ArcDatum).arc.city : null),
      arcClick: (d: object) => onSelectCity((d as ArcDatum).arc.iso2, (d as ArcDatum).arc.city),
      pointHover: (d: object | null) => {
        const p = d as PointDatum | null
        onHoverCity(p && p.kind === 'city' ? p.point.city : null)
      },
      pointClick: (d: object) => {
        const p = d as PointDatum
        if (p.kind === 'hub') onSelectHub(p.origin.iata)
        else onSelectCity(p.point.iso2, p.point.city)
      },
    }),
    [onHoverCity, onSelectCity, onSelectHub],
  )

  const pointColor = useMemo(
    () => (d: object) => {
      const p = d as PointDatum
      if (p.kind === 'hub') {
        const on = originFilter === 'ALL' || originFilter === p.origin.iata
        return on ? '#F8FAFC' : withAlpha('#F8FAFC', 0.35)
      }
      if (p.point.city === selectedCity) return SELECT
      const v = pointViews.get(p.point.city)
      if (!v || !v.active) return withAlpha(v?.color ?? NO_DATA_COLOR, 0.55)
      if (focusCity && p.point.city !== focusCity) return withAlpha(v.color, 0.45)
      if (!focusCity && selectedNation && p.point.iso2 !== selectedNation) return withAlpha(v.color, 0.45)
      return v.color
    },
    [pointViews, originFilter, selectedCity, focusCity, selectedNation],
  )
  const pointRadius = useMemo(
    () => (d: object) => {
      const p = d as PointDatum
      if (p.kind === 'hub') return 0.34
      if (p.point.city === selectedCity || p.point.city === focusCity) return 0.42
      return pointViews.get(p.point.city)?.active ? 0.27 : 0.15
    },
    [pointViews, selectedCity, focusCity],
  )
  // ---- camera: fly only when the target coordinates change (not on every data refresh).
  const flyLat = flyTo?.lat ?? HOME_VIEW.lat
  const flyLng = flyTo?.lng ?? HOME_VIEW.lng
  const flyAlt = flyTo?.altitude ?? HOME_VIEW.altitude
  useEffect(() => {
    const g = globeRef.current
    if (!g || !ready) return
    g.pointOfView({ lat: flyLat, lng: flyLng, altitude: flyAlt }, reducedMotion ? 0 : 1200)
  }, [flyLat, flyLng, flyAlt, ready, reducedMotion])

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
        onHoverCity(null)
      }}
    >
      <Globe
        ref={globeRef}
        width={width}
        height={height}
        rendererConfig={{ antialias: true, alpha: true, powerPreference: 'high-performance' }}
        animateIn={!reducedMotion}
        backgroundColor="rgba(0,0,0,0)"
        globeMaterial={material}
        showAtmosphere
        atmosphereColor="#5b7bb8"
        atmosphereAltitude={0.13}
        onGlobeReady={() => setReady(true)}
        // arcs
        arcsData={arcs as object[]}
        arcStartLat="startLat"
        arcStartLng="startLng"
        arcEndLat="endLat"
        arcEndLng="endLng"
        arcColor={arcColor}
        arcStroke={arcStroke}
        arcAltitudeAutoScale={0.3}
        arcCurveResolution={48}
        arcCircularResolution={4}
        arcDashLength={dash.length}
        arcDashGap={dash.gap}
        arcDashAnimateTime={dash.time}
        arcsTransitionDuration={0}
        arcLabel={labels.arc}
        onArcHover={handlers.arcHover}
        onArcClick={handlers.arcClick}
        // points: 6 hubs + one per monitored city
        pointsData={points}
        pointLat={pointLat}
        pointLng={pointLng}
        pointColor={pointColor}
        pointRadius={pointRadius}
        pointAltitude={pointAltitude}
        pointResolution={10}
        pointsTransitionDuration={0}
        pointLabel={labels.point}
        onPointHover={handlers.pointHover}
        onPointClick={handlers.pointClick}
        // hub beacons + selected-city ping
        ringsData={rings}
        ringColor={ringColor}
        ringMaxRadius="maxRadius"
        ringPropagationSpeed="speed"
        ringRepeatPeriod="period"
        // selected nation outline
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
