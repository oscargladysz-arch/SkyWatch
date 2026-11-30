/** Route / nation display semantics shared by the globe, directory and drill-down. */
import type { NationSummary, RouteStatus, Scores } from '../types/bundles'
import { DEAL_TIERS, NO_DATA_COLOR, WARMING_COLOR, scoreColor } from './colors'

/** Globe/legend color mode: strict = historical deals only; preview = warming routes by provisional score. */
export type ColorMode = 'strict' | 'preview'

export interface StatusScores extends Scores {
  status: RouteStatus
}

/** Display color for any scored route-like object (§7.4 + muted warming/no-data states). */
export function routeColor(r: StatusScores, mode: ColorMode = 'strict'): string {
  if (r.status === 'VERIFIED') {
    if (r.color) return r.color
    return r.deal_score !== null ? scoreColor(r.deal_score) : NO_DATA_COLOR
  }
  if (r.status === 'WARMING_UP') {
    if (mode === 'preview') {
      if (r.provisional_color) return r.provisional_color
      if (r.provisional_value_score !== null) return scoreColor(r.provisional_value_score)
    }
    return WARMING_COLOR
  }
  return NO_DATA_COLOR
}

/** VERIFIED with a STEAL / GREAT_DEAL / GOOD_DEAL tier. */
export function isDeal(r: StatusScores | null | undefined): boolean {
  return Boolean(r && r.status === 'VERIFIED' && r.tier && DEAL_TIERS.has(r.tier))
}

/** 'Warming up 3/7d' (capped at the requirement). */
export function warmupText(sampleDays: number, requiredDays: number, capitalized = false): string {
  const x = Math.max(0, Math.min(sampleDays, requiredDays))
  return `${capitalized ? 'Warming Up' : 'Warming up'} ${x}/${requiredDays}d`
}

export type NationPillKind = 'deal' | 'warming' | 'nodata'

/** What the directory pill for a nation should show. */
export function nationPill(n: NationSummary): NationPillKind {
  if (n.coverage === 'LIVE' && n.best_deal && n.best_deal.drop_pct !== null) return 'deal'
  if (n.coverage === 'NO_DATA') return 'nodata'
  return 'warming'
}

export const SOURCE_LABELS: Readonly<Record<string, string>> = {
  travelpayouts_dates: 'TP dates',
  travelpayouts_latest: 'TP latest',
  serpapi_explore: 'SerpApi',
  demo: 'Demo',
  mock: 'Mock',
}

export const SOURCE_TITLES: Readonly<Record<string, string>> = {
  travelpayouts_dates: 'Travelpayouts prices_for_dates (cached fares)',
  travelpayouts_latest: 'Travelpayouts get_latest_prices (cached fares)',
  serpapi_explore: 'SerpApi Google Travel Explore',
  demo: 'Synthetic demo fare',
  mock: 'Mock API fare',
}
