/**
 * The scrape schedule (ARCHITECTURE.md §10.4, §10.9, §11.1): the cron, the next scrape, STALE and the scrapes per round.
 * The next scrape and STALE exist only for live telemetry: the gate never counts a mock or demo run.
 */
import type { LookupStats, Mode, Schedule } from '../types/bundles'
import { formatUtc, formatUtcTime, plural } from './format'

export interface CronSlot {
  minute: number
  everyHours: number
}

/**
 * Parse the cron shapes SkyWatch uses (UTC): 'M * * * *' (every hour), 'M *\/N * * *' (every N hours)
 * and 'M H * * *' (daily). Null for any other shape.
 */
export function parseCron(cron: string | null | undefined): CronSlot | null {
  const fields = (cron ?? '').trim().split(/\s+/)
  if (fields.length !== 5 || fields.slice(2).some((f) => f !== '*')) return null
  const [minuteField, hourField] = fields
  if (!/^\d{1,2}$/.test(minuteField) || Number(minuteField) > 59) return null
  const minute = Number(minuteField)
  if (hourField === '*') return { minute, everyHours: 1 }
  const step = /^\*\/(\d{1,2})$/.exec(hourField)
  if (step) {
    const everyHours = Number(step[1])
    return everyHours >= 1 && everyHours <= 24 ? { minute, everyHours } : null
  }
  if (/^\d{1,2}$/.test(hourField) && Number(hourField) <= 23) return { minute, everyHours: 24 }
  return null
}

/** Minutes after the start of the newest scrape that counts from which the next one is due: 6 h and 30 min give 330. */
export function scrapeMinutes(cadenceHours: number, toleranceMinutes: number): number {
  return cadenceHours * 60 - toleranceMinutes
}

export type NextScrape = { kind: 'due-from'; at: string } | { kind: 'due-now' } | { kind: 'none' }

/** due-from while schedule.due_from lies ahead, due-now otherwise; none outside live mode. */
export function nextScrape(schedule: Pick<Schedule, 'due_from'>, mode: Mode, nowMs: number): NextScrape {
  if (mode !== 'live') return { kind: 'none' }
  const at = schedule.due_from
  if (at !== null && Date.parse(at) > nowMs) return { kind: 'due-from', at }
  return { kind: 'due-now' }
}

/** Live only: no scrape that counts, or the newest started more than 3 x cadence_hours ago. */
export function isStale(
  schedule: Pick<Schedule, 'last_counting_run_at' | 'cadence_hours'>,
  mode: Mode,
  nowMs: number,
): boolean {
  if (mode !== 'live') return false
  if (schedule.last_counting_run_at === null) return true
  const t = Date.parse(schedule.last_counting_run_at)
  return Number.isNaN(t) || nowMs - t > 3 * schedule.cadence_hours * 3_600_000
}

/** The Next scrape cell of the strip: 'due from 12:47 UTC', 'due now', 'none (demo data)' or 'none (mock data)'. */
export function nextScrapeShort(next: NextScrape, mode: Mode): string {
  switch (next.kind) {
    case 'due-from':
      return `due from ${formatUtcTime(next.at)}`
    case 'due-now':
      return 'due now'
    case 'none':
      return `none (${mode} data)`
  }
}

/** The full next-scrape sentence: the title of the strip cell and a line of the Telemetry & Health view; null outside live mode. */
export function nextScrapeSentence(next: NextScrape): string | null {
  switch (next.kind) {
    case 'due-from':
      return `Next scrape: due from ${formatUtc(next.at)}, at GitHub's next hourly trigger after that.`
    case 'due-now':
      return "Next scrape: due now, at GitHub's next hourly trigger."
    case 'none':
      return null
  }
}

/** The title of the STALE tag and the STALE sentence of the Telemetry & Health view. */
export function staleTitle(cadenceHours: number): string {
  return `No scrape that counts has started in the last ${plural(3 * cadenceHours, 'hour')}. Prices may be older than usual.`
}

/** Searches one trip is taken to need while no run says it. */
const SEARCHES_PER_TRIP = 2

/**
 * The scrapes it takes to check every trip once, at least 1 (§10.9): all trips times the searches per trip of the
 * newest run, over the most searches of one run. `lookups` is null without telemetry.
 */
export function scrapesPerRound(tripsTotal: number, searchesPerScrape: number, lookups: LookupStats | null): number {
  const known = lookups !== null && lookups.trips_checked > 0
  const [searches, trips] = known ? [lookups.attempted, lookups.trips_checked] : [SEARCHES_PER_TRIP, 1]
  // One division of whole numbers, because a rounded average can lift an exact result to the next integer.
  return Math.max(1, Math.ceil((tripsTotal * searches) / (trips * searchesPerScrape)))
}
