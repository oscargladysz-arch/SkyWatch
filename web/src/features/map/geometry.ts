/**
 * The geometry of the range map (ARCHITECTURE.md §10.5; pure, tested): an equal-area map of the world with home in the
 * middle, so a city lies as far from the middle as it is from home and the reach of a trip type is a circle.
 */
import { geoAzimuthalEqualArea, geoPath } from 'd3-geo'
import type { TripType, TripTypeInfo } from '../../types/bundles'
import { formatMinutes } from '../../lib/format'
import { BORDERS, LAND, countryShape } from './world'

export interface Place {
  lat: number
  lon: number
}
export interface Spot {
  city: string
  x: number
  y: number
}

const EARTH_KM = 6371
/** The edge of the map in degrees from home: about 17,200 km, just beyond the farthest watched city. */
const EDGE_DEG = 154.7
const EDGE_SIN = Math.sin((EDGE_DEG * Math.PI) / 360)
/** skywatch/trips.py, min_travel_minutes: 0.4 h on the ground plus the distance at 900 km/h. */
const GROUND_HOURS = 0.4
const CRUISE_KMH = 900

function projectionFor(home: Place, size: number) {
  const r = size / 2
  return geoAzimuthalEqualArea()
    .rotate([-home.lon, -home.lat])
    .clipAngle(EDGE_DEG)
    .translate([r, r])
    .scale(r / (2 * EDGE_SIN))
}

/** Pixels from the middle of the map to a distance from home. */
export function ringRadius(km: number, size: number): number {
  return ((size / 2) * Math.sin(km / EARTH_KM / 2)) / EDGE_SIN
}

/** How far a travel-time limit reaches at best. */
export function reachKm(maxMinutes: number): number {
  return Math.max(0, (maxMinutes / 60 - GROUND_HOURS) * CRUISE_KMH)
}

/** Place on the globe to pixels on a map of `size` x `size`. */
export function projector(home: Place, size: number): (place: Place) => [number, number] {
  const projection = projectionFor(home, size)
  // Only a place beyond the edge has no pixels; it would lie on the rim.
  return ({ lat, lon }) => projection([lon, lat]) ?? [size / 2, 0]
}

/** The SVG paths of all land and of the borders between countries. */
export function mapPaths(home: Place, size: number): { land: string; borders: string } {
  const path = geoPath(projectionFor(home, size)).digits(1)
  return { land: path(LAND) ?? '', borders: path(BORDERS) ?? '' }
}

/** The SVG path of a monitored nation; null when the map data has no shape for it. */
export function countryPath(home: Place, size: number, iso2: string | null): string | null {
  const shape = countryShape(iso2)
  return shape === null ? null : geoPath(projectionFor(home, size)).digits(1)(shape)
}

export interface Ring {
  trip: TripType
  /** The limit, '6 h'; null for a type without one. */
  hours: string | null
  radius: number
}

/** One circle per trip type that is switched on, the widest first. No circle goes beyond the edge of the map. */
export function rangeRings(tripTypes: readonly TripTypeInfo[], size: number): Ring[] {
  const edgeKm = (EDGE_DEG * Math.PI * EARTH_KM) / 180
  return tripTypes
    .filter((t) => t.enabled)
    .map((t): Ring & { km: number } => {
      const limit = t.max_travel_minutes
      const km = limit === null ? Infinity : reachKm(limit)
      return { trip: t.trip, hours: limit === null ? null : formatMinutes(limit), radius: km >= edgeKm ? size / 2 : ringRadius(km, size), km }
    })
    .sort((a, b) => b.km - a.km)
    .map(({ trip, hours, radius }) => ({ trip, hours, radius }))
}

/** Where the limit of a ring is written: just inside it, in the southwest, where few cities are. */
export function ringLabels(rings: readonly Ring[], size: number): Array<{ hours: string; x: number; y: number }> {
  return rings.flatMap(({ hours, radius }, i) => {
    if (hours === null) return []
    const bearing = ((i === rings.length - 1 ? 252 : 232) * Math.PI) / 180
    const r = radius - 14
    return [{ hours, x: size / 2 + r * Math.sin(bearing), y: size / 2 - r * Math.cos(bearing) }]
  })
}

export interface LabelBox {
  left: number
  top: number
  width: number
  height: number
}
export interface LabelWish extends Spot {
  text: string
  /** Keep the label even where it covers other cities. */
  always?: boolean
}
export interface MapLabel extends LabelBox {
  city: string
  text: string
  /** The side of the dot the label stands on. */
  side: 'left' | 'right'
}

// B612 bold at 12 px, 5 px of padding on both sides.
const CHAR_WIDTH = 7.3
const LABEL_PADDING = 10
const LABEL_HEIGHT = 18
const LABEL_GAP = 9
/** A label may lie over this many other cities. */
const MAX_COVERED = 3

const overlaps = (a: LabelBox, b: LabelBox) =>
  a.left < b.left + b.width && b.left < a.left + a.width && a.top < b.top + b.height && b.top < a.top + a.height

/**
 * Places for the city labels, in order of the wishes: beside the dot, away from home when that side is free, else on the
 * other side. A wish without a free side gets no label.
 */
export function placeLabels(
  wishes: readonly LabelWish[],
  { size, dots, taken }: { size: number; dots: readonly Spot[]; taken: readonly LabelBox[] },
): MapLabel[] {
  const placed: MapLabel[] = []
  for (const { city, x, y, text, always = false } of wishes) {
    const width = Math.ceil(text.length * CHAR_WIDTH) + LABEL_PADDING
    const top = Math.min(Math.max(y - LABEL_HEIGHT / 2, 0), size - LABEL_HEIGHT)
    const sides: Array<Pick<MapLabel, 'side' | 'left'>> = [
      { side: 'right', left: x + LABEL_GAP },
      { side: 'left', left: x - LABEL_GAP - width },
    ]
    if (x < size / 2) sides.reverse()
    const boxes = sides
      .map((side) => ({ ...side, top, width, height: LABEL_HEIGHT }))
      .filter((b) => b.left >= 0 && b.left + width <= size && ![...taken, ...placed].some((other) => overlaps(b, other)))
      .map((box) => ({ box, covered: dots.filter((d) => d.city !== city && overlaps(box, { left: d.x, top: d.y, width: 0, height: 0 })).length }))
      .filter(({ covered }) => always || covered <= MAX_COVERED)
      .sort((a, b) => a.covered - b.covered)
    if (boxes.length > 0) placed.push({ city, text, ...boxes[0].box })
  }
  return placed
}

/** What the pointer is on; a route stands for its city. */
export type MapTarget = { kind: 'home' } | { kind: 'city'; city: string }

const HOME_REACH = 9
const CITY_REACH = 11
const ROUTE_REACH = 5
/** All routes start at home, so none is meant this close to it. */
const ROUTES_APART = 20

/** The distance from a point to the line between a and b. */
function lineDistance(x: number, y: number, a: { x: number; y: number }, b: { x: number; y: number }): number {
  const dx = b.x - a.x
  const dy = b.y - a.y
  const length = dx * dx + dy * dy
  const t = length === 0 ? 0 : Math.min(1, Math.max(0, ((x - a.x) * dx + (y - a.y) * dy) / length))
  return Math.hypot(x - a.x - t * dx, y - a.y - t * dy)
}

/** The nearest of `spots` within `reach`, by `distance`. */
function nearest(spots: readonly Spot[], reach: number, distance: (s: Spot) => number): string | null {
  let best: { city: string; d: number } | null = null
  for (const s of spots) {
    const d = distance(s)
    if (d <= reach && (best === null || d < best.d)) best = { city: s.city, d }
  }
  return best?.city ?? null
}

/** What a pointer at (x, y) means: home, the nearest city, else the city of the nearest route. */
export function pickTarget(
  x: number,
  y: number,
  { home, cities, routes }: { home: { x: number; y: number }; cities: readonly Spot[]; routes: readonly Spot[] },
): MapTarget | null {
  const fromHome = Math.hypot(x - home.x, y - home.y)
  if (fromHome <= HOME_REACH) return { kind: 'home' }
  const city = nearest(cities, CITY_REACH, (s) => Math.hypot(x - s.x, y - s.y))
  if (city !== null) return { kind: 'city', city }
  if (fromHome < ROUTES_APART) return null
  const route = nearest(routes, ROUTE_REACH, (s) => lineDistance(x, y, home, s))
  return route === null ? null : { kind: 'city', city: route }
}
