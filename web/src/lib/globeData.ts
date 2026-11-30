/**
 * Globe clutter control (pure, tested):
 *  - ALL origins: only the single best-deal arc per city (is_city_best, §7.6).
 *  - One origin: every arc from that origin.
 *  - Focused city (hover / selection): all of its arcs (up to 6) regardless of filters.
 *  - Deal slider > 0: only VERIFIED arcs with drop_pct >= X.
 */
import type { GlobeArc, OriginCode, RouteStatus } from '../types/bundles'
import { NO_DATA_COLOR, withAlpha } from './colors'
import { type ColorMode, routeColor } from './deals'

export type OriginFilter = 'ALL' | OriginCode

export interface ArcQuery {
  origin: OriginFilter
  /** Minimum drop % (0 = all flights). */
  minDrop: number
  /** City whose arcs are revealed (hovered or selected). */
  focusCity: string | null
}

export function passesDealFilter(arc: Pick<GlobeArc, 'status' | 'drop_pct'>, minDrop: number): boolean {
  if (minDrop <= 0) return true
  return arc.status === 'VERIFIED' && arc.drop_pct !== null && arc.drop_pct >= minDrop
}

export function selectArcs(arcs: readonly GlobeArc[], q: ArcQuery): GlobeArc[] {
  const out: GlobeArc[] = []
  for (const a of arcs) {
    if (q.focusCity && a.city === q.focusCity) {
      out.push(a)
      continue
    }
    const inScope = q.origin === 'ALL' ? a.is_city_best : a.origin === q.origin
    if (inScope && passesDealFilter(a, q.minDrop)) out.push(a)
  }
  return out
}

/** Route arcs grouped by city, for per-origin point coloring and tooltips. */
export function arcsByCity(arcs: readonly GlobeArc[]): Map<string, GlobeArc[]> {
  const m = new Map<string, GlobeArc[]>()
  for (const a of arcs) {
    const list = m.get(a.city)
    if (list) list.push(a)
    else m.set(a.city, [a])
  }
  return m
}

export interface PointView {
  color: string
  status: RouteStatus
  /** The route this point currently represents (best overall, or the filtered origin's route). */
  arc: GlobeArc | null
  /** False when the deal slider / origin filter excludes this city (drawn small and muted). */
  active: boolean
}

export function pointView(
  cityArcs: readonly GlobeArc[] | undefined,
  origin: OriginFilter,
  minDrop: number,
  mode: ColorMode,
): PointView {
  const arc =
    (origin === 'ALL' ? cityArcs?.find((a) => a.is_city_best) : cityArcs?.find((a) => a.origin === origin)) ?? null
  if (!arc) {
    // No fare for this origin / city: the point stays clickable but reads as "no data".
    return { color: NO_DATA_COLOR, status: 'NO_DATA', arc: null, active: false }
  }
  const active = passesDealFilter(arc, minDrop)
  return { color: routeColor(arc, mode), status: arc.status, arc, active }
}

/**
 * Arc stroke colors: faint at the hub end (all six hubs sit within ~330 km, so the
 * origin end would otherwise be one bright blob) and full strength at the destination.
 */
export function arcGradient(arc: GlobeArc, mode: ColorMode, emphasis: 'normal' | 'focus' | 'dim'): [string, string] {
  const base = routeColor(arc, mode)
  const muted = arc.status === 'WARMING_UP' && mode === 'strict'
  if (emphasis === 'dim') return [withAlpha(base, 0.02), withAlpha(base, 0.1)]
  if (emphasis === 'focus') return [withAlpha(base, 0.6), withAlpha(base, 1)]
  return muted ? [withAlpha(base, 0.04), withAlpha(base, 0.32)] : [withAlpha(base, 0.08), withAlpha(base, 0.78)]
}
