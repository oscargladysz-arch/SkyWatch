/**
 * The words of the status line under the header (ARCHITECTURE.md §10.4; pure, tested): how the newest run went, what
 * its searches found and how many prices there are.
 */
import type { HealthStatus, StopReason, SummaryBundle, TelemetryDoc } from '../types/bundles'
import type { DataError } from './data'
import { formatPct, formatRelative, formatUtcTime, plural } from './format'
import { isStale, nextScrape, nextScrapeWords, staleTitle } from './schedule'
import { HEALTH_LABEL, providerName, reasonText } from './status'

/** One sentence without its full stop. `wide` follows the text where there is room for it. */
export interface StatusText {
  text: string
  wide?: string
}

export interface StatusLine {
  /** The health icon; null draws the ring of an unknown health. */
  icon: HealthStatus | null
  /** The bold words: 'Healthy', 'Stale', 'Error, stale', 'Health data unavailable'. */
  word: string
  health: StatusText[]
  /** Null while telemetry loads and without it. */
  searches: StatusText[] | null
  prices: StatusText[]
  /** Everything after the bold words, for a narrow page. */
  short: string
}

const DAY_MS = 24 * 3_600_000

/** What ended the searches, after 'N trips checked'. */
const STOP_CLAUSE: Readonly<Record<StopReason, string>> = {
  all_checked: ', none left to check',
  time_budget: ', then the time limit was reached',
  request_budget: ', then the search limit was reached',
  error_streak: ', then too many errors in a row stopped the run',
  http_block: ', then the source blocked the run',
  redirect: ', then the source redirected the run',
  bot_check: ', then the source asked for a bot check',
  disabled: ', searches are switched off',
}

const sentence = ({ text, wide = '' }: StatusText, withWide = false) => `${text}${withWide ? wide : ''}.`

function pricesOf(summary: SummaryBundle, nowMs: number): { lines: StatusText[]; short: string } {
  const { trips_with_fares: priced, trips_total: total, trips_verified: scored, baseline_maturity_pct: share } = summary.stats
  if (priced === 0) {
    const text = `None of ${plural(total, 'trip')} has a price yet`
    return { lines: [{ text }], short: `${text}.` }
  }
  const today = summary.globe.arcs.filter((t) => nowMs - Date.parse(t.observed_at) < DAY_MS).length
  const trips = `${priced} of ${plural(total, 'trip')} ${priced === 1 ? 'has' : 'have'} a price`
  return {
    lines: [
      { text: trips, wide: `, ${today} checked in 24 hours` },
      scored === 0
        ? { text: 'None of them has a deal score yet' }
        : { text: `${scored} of them ${scored === 1 ? 'has' : 'have'} a deal score`, wide: ` (${formatPct(share)})` },
    ],
    short: `${trips}, ${scored === 0 ? 'none' : scored} a deal score.`,
  }
}

function searchesOf({ lookups, providers }: TelemetryDoc): StatusText[] {
  const { attempted, found, trips_checked: trips, stop_reason: stop } = lookups
  const names = Object.keys(providers).sort().map(providerName).join(' and ')
  const searches = `${plural(attempted, 'search', 'searches')}${names ? ` on ${names}` : ''} found a price`
  return [
    { text: attempted === 0 ? 'The newest run made no search' : `${found === 0 ? 'None' : found} of ${searches}` },
    {
      text: trips === 0 ? 'No trip checked' : `${plural(trips, 'trip')} checked`,
      wide: stop === null ? ', and the searches did not finish' : STOP_CLAUSE[stop],
    },
  ]
}

function healthOf(telemetry: TelemetryDoc, nowMs: number): Pick<StatusLine, 'icon' | 'word' | 'health' | 'short'> {
  const { health, schedule, mode } = telemetry
  const stale = isStale(schedule, mode, nowMs)
  const ago = `Last scrape ${formatRelative(schedule.last_run_at, nowMs)}`
  const last: StatusText = { text: `${ago}, at ${formatUtcTime(schedule.last_run_at)}` }
  const label = HEALTH_LABEL[health.status]
  if (stale) {
    const second = { text: staleTitle(schedule.cadence_hours).slice(0, -1) }
    const healthy = health.status === 'HEALTHY'
    return {
      icon: healthy ? 'DEGRADED' : health.status,
      word: healthy ? 'Stale' : `${label}, stale`,
      health: [last, second],
      short: `${ago}. ${sentence(second)}`,
    }
  }
  if (health.reasons.length > 0) {
    const more = health.reasons.length - 1
    const second = { text: reasonText(health.reasons[0]), wide: more > 0 ? `, and ${plural(more, 'more reason')}` : '' }
    return { icon: health.status, word: label, health: [last, second], short: `${ago}. ${sentence(second)}` }
  }
  const next = nextScrapeWords(nextScrape(schedule, mode, nowMs))
  const second: StatusText =
    next === null
      ? { text: `${mode === 'mock' ? 'Mock' : 'Demo'} data has no next scrape` }
      : { text: `The next is ${next}`, wide: ", at GitHub's next hourly trigger" }
  return { icon: health.status, word: label, health: [last, second], short: `${ago}${next === null ? '' : `, next ${next}`}.` }
}

/** The status line for the clock `nowMs`. Without telemetry it keeps what the summary knows. */
export function statusLine(summary: SummaryBundle, telemetry: TelemetryDoc | null, error: DataError | null, nowMs: number): StatusLine {
  const prices = pricesOf(summary, nowMs)
  if (telemetry !== null) {
    const health = healthOf(telemetry, nowMs)
    return { ...health, searches: searchesOf(telemetry), prices: prices.lines, short: `${health.short} ${prices.short}` }
  }
  const rest = { icon: null, searches: null, prices: prices.lines }
  if (error === null) return { ...rest, word: 'Loading the newest run…', health: [], short: prices.short }
  const upgrade = error.kind === 'upgrade'
  const text = upgrade ? 'The next scrape writes it in the new format' : 'The prices on this page did load'
  return {
    ...rest,
    word: upgrade ? 'Health data is being upgraded' : 'Health data unavailable',
    health: [{ text }],
    short: `${text}. ${prices.short}`,
  }
}
