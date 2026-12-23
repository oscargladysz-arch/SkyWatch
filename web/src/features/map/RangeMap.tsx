/**
 * The range map (ARCHITECTURE.md §10.5): plain SVG with home in the middle, the reach of each trip type as a ring, one
 * straight route per drawn trip and one dot per city. The pointer picks the nearest city or route; the nation list is the
 * way in for the keyboard and for screen readers.
 */
import { type PointerEvent, memo, useMemo } from 'react'
import type { GlobeArc, GlobePoint, LatLon, TripType, TripTypeInfo } from '../../types/bundles'
import { type ColorMode, tripColor } from '../../lib/deals'
import { type PointView, namedCities } from '../../lib/globeData'
import { type LabelWish, type MapTarget, type Ring, countryPath, mapPaths, pickTarget, placeLabels, projector, rangeRings, ringLabels } from './geometry'

const WATER: Readonly<Record<TripType, string>> = { long_weekend: 'fill-near', break_8: 'fill-mid', break_11: 'fill-far' }

/** Water, land and borders: they change only with the size of the map. */
const Chart = memo(function Chart({ home, size, rings }: { home: LatLon; size: number; rings: readonly Ring[] }) {
  const { land, borders } = useMemo(() => mapPaths(home, size), [home, size])
  const r = size / 2
  return (
    <>
      <circle cx={r} cy={r} r={r} className="fill-far" />
      {rings.map((ring) => (
        <circle key={ring.trip} cx={r} cy={r} r={ring.radius} className={WATER[ring.trip]} />
      ))}
      <path d={land} fill="#fff" fillOpacity="0.17" />
      <path d={borders} fill="none" stroke="#fff" strokeOpacity="0.13" strokeWidth="0.75" />
    </>
  )
})

export interface RangeMapProps {
  size: number
  home: LatLon
  points: readonly GlobePoint[]
  tripTypes: readonly TripTypeInfo[]
  /** The drawn trips, one per city. */
  arcs: readonly GlobeArc[]
  pointViews: ReadonlyMap<string, PointView>
  /** The cities of the best deals, the best first: thicker routes, larger dots and labels. */
  topCities: readonly string[]
  mode: ColorMode
  selectedNation: string | null
  selectedCity: string | null
  hoverCity: string | null
  onHover: (target: MapTarget | null) => void
  onSelectCity: (iso2: string, city: string) => void
}

export function RangeMap(props: RangeMapProps) {
  const { size, home, points, tripTypes, arcs, pointViews, topCities, mode, selectedNation, selectedCity, hoverCity, onHover, onSelectCity } = props
  const r = size / 2
  const rings = useMemo(() => rangeRings(tripTypes, size), [tripTypes, size])
  const spots = useMemo(() => {
    const project = projector(home, size)
    return new Map(
      points.map((p) => {
        const [x, y] = project(p)
        return [p.city, { city: p.city, x, y, point: p }]
      }),
    )
  }, [home, size, points])
  const nationPath = useMemo(() => countryPath(home, size, selectedNation), [home, size, selectedNation])
  const hours = useMemo(() => ringLabels(rings, size), [rings, size])

  const isSelected = (p: GlobePoint) => (selectedCity !== null ? p.city === selectedCity : p.iso2 === selectedNation)
  const routes = arcs.flatMap((arc) => {
    const spot = spots.get(arc.city)
    if (!spot) return []
    const top = topCities.includes(arc.city)
    const selected = isSelected(spot.point)
    const hovered = arc.city === hoverCity
    return [{ arc, spot, top, selected, hovered, layer: selected ? 3 : hovered ? 2 : top ? 1 : 0 }]
  })
  routes.sort((a, b) => a.layer - b.layer)

  const labels = useMemo(() => {
    const wishes = namedCities(points, pointViews, { selectedNation, selectedCity, topCities }).flatMap(({ city, text }): LabelWish[] => {
      const spot = spots.get(city)
      return spot ? [{ ...spot, text, always: selectedNation !== null }] : []
    })
    const taken = [
      { left: r - 8, top: r - 8, width: 16, height: 16 },
      ...hours.map(({ x, y }) => ({ left: x - 15, top: y - 8, width: 30, height: 16 })),
    ]
    return placeLabels(wishes, { size, dots: [...spots.values()], taken })
  }, [spots, pointViews, selectedCity, selectedNation, points, topCities, hours, size, r])

  /** What lies under the pointer of an event. */
  const targetOf = (e: { clientX: number; clientY: number; currentTarget: Element }) => {
    const box = e.currentTarget.getBoundingClientRect()
    return pickTarget(e.clientX - box.left, e.clientY - box.top, {
      home: { x: r, y: r },
      cities: [...spots.values()],
      routes: routes.map(({ spot }) => spot),
    })
  }
  const onPointerMove = (e: PointerEvent<SVGSVGElement>) => {
    if (e.pointerType !== 'touch') onHover(targetOf(e))
  }

  return (
    <>
      <svg
        aria-hidden="true"
        data-testid="range-map"
        width={size}
        height={size}
        viewBox={`0 0 ${size} ${size}`}
        className={hoverCity === null ? 'block' : 'block cursor-pointer'}
        onPointerMove={onPointerMove}
        onPointerLeave={() => onHover(null)}
        onClick={(e) => {
          const target = targetOf(e)
          const spot = target?.kind === 'city' ? spots.get(target.city) : undefined
          if (spot) onSelectCity(spot.point.iso2, spot.city)
        }}
      >
        <Chart home={home} size={size} rings={rings} />
        {nationPath !== null && (
          <path d={nationPath} data-nation={selectedNation} className="fill-route-map stroke-route-map" fillOpacity="0.35" strokeWidth="1.5" />
        )}
        <g fill="none" strokeLinecap="round">
          {routes.map(({ arc, spot, top, selected, hovered }) => (
            <path
              key={arc.key}
              data-route={arc.city}
              d={`M${r} ${r}L${spot.x.toFixed(1)} ${spot.y.toFixed(1)}`}
              stroke={selected ? 'var(--color-route-map)' : tripColor(arc, mode)}
              strokeWidth={selected || hovered ? 3 : top && selectedNation === null ? 2.25 : 1}
              strokeOpacity={selected || hovered ? 1 : selectedNation !== null ? 0.18 : top ? 1 : arc.status === 'VERIFIED' || mode === 'preview' ? 0.6 : 0.38}
            />
          ))}
        </g>
        {[...spots.values()].map(({ city, x, y, point }) => {
          const view = pointViews.get(city)
          const at = { 'data-city': city, cx: x.toFixed(1), cy: y.toFixed(1) }
          if (isSelected(point)) return <circle key={city} {...at} r="6" className="fill-route-map" stroke="#fff" strokeWidth="2" />
          if (view?.kind === 'not-eligible') return <circle key={city} {...at} r="1.75" fill="none" stroke="#fff" strokeOpacity="0.5" />
          if (view?.kind !== 'priced') return <circle key={city} {...at} r="3" className="fill-far" stroke="#B9CBD6" strokeWidth="1.25" />
          const large = topCities.includes(city) || city === hoverCity
          return (
            <circle key={city} {...at} r={large ? 4.5 : 3} fill={view.color} fillOpacity={selectedNation !== null && city !== hoverCity ? 0.5 : 1} className="stroke-ink" />
          )
        })}
        <circle cx={r} cy={r} r="6" fill="#fff" />
        <circle cx={r} cy={r} r="2.5" className="fill-ink" />
      </svg>
      <div aria-hidden="true" data-testid="map-labels" className="pointer-events-none absolute inset-0 text-xs whitespace-nowrap text-white">
        {hours.map((h) => (
          <span key={h.hours} className="absolute -translate-1/2" style={{ left: h.x, top: h.y }}>
            {h.hours}
          </span>
        ))}
        {labels.map((l) => (
          <span
            key={l.city}
            data-label={l.city}
            className="absolute rounded-[3px] bg-ink px-1.25 py-px font-bold"
            style={{ top: l.top, ...(l.side === 'right' ? { left: l.left } : { right: size - l.left - l.width }) }}
          >
            {l.text}
          </span>
        ))}
      </div>
    </>
  )
}
