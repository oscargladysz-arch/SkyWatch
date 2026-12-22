/**
 * Test fixtures: the deterministic demo bundles that src/test/globalSetup.ts generates into
 * web/.test-data/ with scripts/make-sample-data.mjs. Never web/public/data, which holds
 * whatever the latest live scrape exported.
 */
import { readFileSync, readdirSync } from 'node:fs'
import { join } from 'node:path'
import type { CityDetail, NationBundle, SummaryBundle, TelemetryDoc, TripDetail } from '../types/bundles'

// vite.config.ts passes the absolute web/ path (import.meta.url is not a file: URL under jsdom).
export const WEB_ROOT = process.env.SKYWATCH_WEB_ROOT ?? process.cwd()
export const DATA_DIR = join(WEB_ROOT, '.test-data') + '/'
const MASTER = join(WEB_ROOT, '..', 'config', 'nations_master.json')

const readJson = <T,>(path: string): T => JSON.parse(readFileSync(path, 'utf8')) as T

export const loadSummary = (): SummaryBundle => readJson<SummaryBundle>(`${DATA_DIR}summary.json`)
export const loadTelemetry = (): TelemetryDoc => readJson<TelemetryDoc>(`${DATA_DIR}telemetry.json`)

export function nationFiles(): string[] {
  return readdirSync(`${DATA_DIR}nations`)
    .filter((f) => f.endsWith('.json'))
    .sort()
}

export const loadNation = (file: string): NationBundle => readJson<NationBundle>(`${DATA_DIR}nations/${file}`)

/** The ISO codes of the catalog nations, in master order (config/nations_master.json). */
export function masterIsoCodes(): string[] {
  return readJson<{ nations: Array<{ iso2: string }> }>(MASTER).nations.map((n) => n.iso2)
}

export interface FoundTrip {
  nation: NationBundle
  city: CityDetail
  trip: TripDetail
}
type TripPredicate = (trip: TripDetail, city: CityDetail, nation: NationBundle) => boolean

/** Every trip of the nation files, in file order, then city and slot order. */
export function* allTrips(): Generator<FoundTrip> {
  for (const file of nationFiles()) {
    const nation = loadNation(file)
    for (const city of nation.cities) for (const trip of city.trips) yield { nation, city, trip }
  }
}

/** The first trip of allTrips that matches; undefined when none does. */
export function findTrip(predicate: TripPredicate): FoundTrip | undefined {
  for (const found of allTrips()) if (predicate(found.trip, found.city, found.nation)) return found
  return undefined
}

/** findTrip that fails when the sample data has no such trip. `what` names it: "trip with a price". */
export function mustFindTrip(what: string, predicate: TripPredicate): FoundTrip {
  const found = findTrip(predicate)
  if (!found) throw new Error(`the sample data has no ${what}`)
  return found
}

/** The label of an active slot, from summary.calendar.slots. */
export function slotLabel(summary: SummaryBundle, id: string): string {
  const slot = summary.calendar.slots.find((s) => s.id === id)
  if (!slot) throw new Error(`slot ${id} is not active in the test data`)
  return slot.label
}
