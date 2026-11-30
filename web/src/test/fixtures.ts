/**
 * Test fixtures: the deterministic demo bundles that src/test/globalSetup.ts generates into
 * web/.test-data/ with scripts/make-sample-data.mjs. Never web/public/data, which holds
 * whatever the latest live scrape exported.
 */
import { readFileSync, readdirSync } from 'node:fs'
import { join } from 'node:path'
import type { NationBundle, SummaryBundle, TelemetryDoc } from '../types/bundles'

// vite.config.ts passes the absolute web/ path (import.meta.url is not a file: URL under jsdom).
const WEB_ROOT = process.env.SKYWATCH_WEB_ROOT ?? process.cwd()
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

/** The canonical 167 ISO codes, in master order (config/nations_master.json). */
export function masterIsoCodes(): string[] {
  return readJson<{ nations: Array<{ iso2: string }> }>(MASTER).nations.map((n) => n.iso2)
}
