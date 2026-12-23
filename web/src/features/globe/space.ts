/** Where routes and names go on the globe (pure, tested). */
import { geoDistance } from 'd3-geo'
import type { LatLon } from '../../types/bundles'

/**
 * How high the route from a to b rises, in radii of the globe: its middle stays just above the ground. globe.gl draws a
 * cubic curve with its two inner points over the first and the third quarter of the way, at one and a half times the
 * height, so a long route needs more of it.
 */
export function routeHeight(a: LatLon, b: LatLon): number {
  const angle = geoDistance([a.lon, a.lat], [b.lon, b.lat])
  const quarter = Math.cos(angle / 4)
  return (1.025 - 0.25 * Math.cos(angle / 2) - 0.75 * quarter) / (1.125 * quarter)
}

/** A name on the globe is about this high and this wide, in degrees at the middle of the view. */
const NAME_LAT = 5
const NAME_LON = 26

/** The places whose names do not cover the name of an earlier one. The globe keeps north up, so names lie along the parallels. */
export function apart<T extends LatLon>(places: readonly T[]): T[] {
  const kept: T[] = []
  for (const p of places) {
    const free = kept.every((k) => {
      const lon = Math.abs(((p.lon - k.lon + 540) % 360) - 180) * Math.cos((p.lat * Math.PI) / 180)
      return Math.abs(p.lat - k.lat) >= NAME_LAT || lon >= NAME_LON
    })
    if (free) kept.push(p)
  }
  return kept
}
