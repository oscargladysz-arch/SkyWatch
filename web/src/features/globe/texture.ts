/** The surface of the globe, drawn at runtime: the reach of the trip types, land and borders, as on the range map. */
import { geoCircle, geoEquirectangular, geoPath } from 'd3-geo'
import type { LatLon, TripTypeInfo } from '../../types/bundles'
import { reachKm } from '../map/geometry'
import { BORDERS, LAND } from '../map/world'

/** The tokens near, mid, far and route-map of index.css: three.js cannot read CSS variables. */
export const GLOBE_COLORS = {
  long_weekend: '#3B7592',
  break_8: '#235672',
  break_11: '#133C56',
  route: '#FFB0EA',
  noPrice: '#B9CBD6',
} as const

/** Kilometres per degree of a great circle. */
const DEGREE_KM = 111.195

/** An equirectangular picture of the world with longitude -180 at its left edge, or null without a 2D canvas. */
export function drawGlobeTexture(home: LatLon, tripTypes: readonly TripTypeInfo[], width = 2048): HTMLCanvasElement | null {
  const canvas = document.createElement('canvas')
  canvas.width = width
  canvas.height = width / 2
  const ctx = canvas.getContext('2d')
  if (!ctx) return null
  const projection = geoEquirectangular()
    .scale(width / (2 * Math.PI))
    .translate([width / 2, width / 4])
  const path = geoPath(projection, ctx)
  const draw = (shape: Parameters<typeof path>[0]) => {
    ctx.beginPath()
    path(shape)
  }

  ctx.fillStyle = GLOBE_COLORS.break_11
  ctx.fillRect(0, 0, width, width / 2)
  for (const { trip, max_travel_minutes: limit } of tripTypes.toReversed()) {
    if (limit === null || trip === 'break_11') continue
    draw(geoCircle().center([home.lon, home.lat]).radius(reachKm(limit) / DEGREE_KM)())
    ctx.fillStyle = GLOBE_COLORS[trip]
    ctx.fill()
  }
  draw(LAND)
  ctx.fillStyle = 'rgba(255,255,255,0.17)'
  ctx.fill()
  draw(BORDERS)
  ctx.strokeStyle = 'rgba(255,255,255,0.2)'
  ctx.stroke()
  return canvas
}
