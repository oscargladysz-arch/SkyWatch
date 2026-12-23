/** Trip display rules shared by the map, the nation list and the nation panel. */
import type { CalendarBlock, FareSource, Scores, TripStatus, TripTypeInfo } from '../types/bundles'
import { DEAL_TIERS, NO_DATA_COLOR, WARMING_COLOR } from './colors'
import { plural } from './format'

/**
 * The color mode of the map (§10.5): "Deal score" colors a VERIFIED trip by its deal score and a warming trip cyan;
 * "Preview score" colors every trip with a price by its preview score.
 */
export type ColorMode = 'deal' | 'preview'

/** The part of a TripRef, GlobeArc or TripDetail that decides its color and pills. */
interface StatusAndScores {
  status: TripStatus
  scores: Scores
}

/** Display color of a trip (§7.4, §10.5): slate when the mode has no color for it. */
export function tripColor(t: StatusAndScores, mode: ColorMode = 'deal'): string {
  if (mode === 'preview') return t.scores.provisional_color ?? NO_DATA_COLOR
  if (t.status === 'VERIFIED') return t.scores.color ?? NO_DATA_COLOR
  return t.status === 'WARMING_UP' ? WARMING_COLOR : NO_DATA_COLOR
}

/** VERIFIED with a STEAL, GREAT_DEAL or GOOD_DEAL tier. */
export function isDeal(t: StatusAndScores | null | undefined): boolean {
  return Boolean(t && t.status === 'VERIFIED' && t.scores.tier !== null && DEAL_TIERS.has(t.scores.tier))
}

/** The earlier days with a price, capped at the requirement: { done: 2, text: '2 of 7 days' }. */
export function warmupDays(sampleDays: number, requiredDays: number): { done: number; text: string } {
  const done = Math.max(0, Math.min(sampleDays, requiredDays))
  return { done, text: `${done} of ${plural(requiredDays, 'day')}` }
}

/** 'Warming up, 2 of 7 days' */
export function warmupText(sampleDays: number, requiredDays: number): string {
  return `Warming up, ${warmupDays(sampleDays, requiredDays).text}`
}

/** The title of the warm-up meter: why a trip seen today for the first time still says 0. */
export function warmupTitle(requiredDays: number): string {
  return `A deal score needs a price on ${plural(requiredDays, 'earlier day')}. The price of a day counts from the next day on.`
}

/** The trip types that have an active slot today (calendar.slots), in TRIP_TYPES order, with their labels. */
export function activeTripTypes(calendar: Pick<CalendarBlock, 'trip_types' | 'slots'>): TripTypeInfo[] {
  return calendar.trip_types.filter((t) => calendar.slots.some((s) => s.trip === t.trip))
}

export const SOURCE_LABELS: Readonly<Record<FareSource, string>> = {
  kiwi: 'Kiwi.com',
  demo: 'Demo price',
  mock: 'Mock price',
}

export const SOURCE_TITLES: Readonly<Record<FareSource, string>> = {
  kiwi: 'A live fare from Kiwi.com',
  demo: 'A made-up price from the demo data, not a looked-up fare',
  mock: 'A price from the fake source of a mock run, not a looked-up fare',
}
