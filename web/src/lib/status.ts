/** Health, source and search wording of the telemetry strip and the Telemetry & Health view (ARCHITECTURE.md §10.4, §10.9). */
import type { HealthStatus, LookupStats, OutcomeCounts, ProviderStatus, StopReason, SummarySettings } from '../types/bundles'
import { formatDuration, plural } from './format'
import { scrapesPerRound } from './schedule'

export function cx(...classes: Array<string | false | null | undefined>): string {
  return classes.filter(Boolean).join(' ')
}

/** Health colors (always shipped with an icon + the status word). */
export const HEALTH_COLOR: Readonly<Record<HealthStatus, string>> = {
  HEALTHY: '#4ADE80',
  DEGRADED: '#FBBF24',
  ERROR: '#EF4444',
}

export const PROVIDER_TONE: Readonly<Record<ProviderStatus, HealthStatus | 'NEUTRAL'>> = {
  ok: 'HEALTHY',
  blocked: 'DEGRADED',
  error: 'ERROR',
  disabled: 'NEUTRAL',
}

export const PROVIDER_LABEL: Readonly<Record<ProviderStatus, string>> = {
  ok: 'OK',
  blocked: 'Blocked',
  error: 'Error',
  disabled: 'Off',
}

/** The sentence under the status label of a source panel. */
export const PROVIDER_SENTENCE: Readonly<Record<ProviderStatus, string>> = {
  ok: 'The source answered in the newest run.',
  blocked: 'The source stopped the newest run (HTTP block, redirect or bot check). The run still counts for the schedule.',
  error: 'Nothing was answered in the newest run. The next hourly run tries again.',
  disabled: 'Searches are switched off (not on a GitHub-hosted runner, or in the settings).',
}

/** Display names of the providers that telemetry.providers can hold. */
export const PROVIDER_NAMES: Readonly<Record<string, string>> = {
  kiwi: 'Kiwi.com',
}

/** The display name of a provider key; a key without one shows as itself. */
export function providerName(key: string): string {
  return Object.hasOwn(PROVIDER_NAMES, key) ? PROVIDER_NAMES[key] : key
}

/** Why the search loop stopped, in words ("Stopped: …"). */
export const STOP_REASON_TEXT: Readonly<Record<StopReason, string>> = {
  all_checked: 'every trip was checked',
  time_budget: 'time limit reached',
  request_budget: 'request limit reached',
  error_streak: 'too many errors in a row',
  http_block: 'the source blocked the run',
  redirect: 'the source redirected the run',
  bot_check: 'the source asked for a bot check',
  disabled: 'searches are switched off',
}

/** STOP_REASON_TEXT, with null for searches or a run that an exception ended (§9.3). */
export function stopReasonText(reason: StopReason | null): string {
  return reason === null ? 'the searches did not finish' : STOP_REASON_TEXT[reason]
}

/** Search outcomes in the order of the counters. */
export const OUTCOME_LABELS: Readonly<Record<keyof OutcomeCounts, string>> = {
  attempted: 'Searches',
  found: 'Found a price',
  empty: 'Nothing that fits',
  invalid: 'Not accepted',
  errors: 'Errors',
}

/** One line of "What to expect": the words it starts with, and the rest. */
export interface Expectation {
  lead: string
  text: string
}

/** "What to expect" (§10.9). `lookups` are the searches of the newest run, null without telemetry. */
export function whatToExpect(
  tripsTotal: number,
  settings: Pick<SummarySettings, 'searches_per_scrape' | 'min_baseline_days' | 'fare_ttl_hours'>,
  lookups: LookupStats | null,
): Expectation[] {
  const scrapes = scrapesPerRound(tripsTotal, settings.searches_per_scrape, lookups)
  const days = settings.min_baseline_days
  const checks =
    scrapes === 1
      ? [{ lead: 'First answer', text: 'Every scrape checks every trip.' }]
      : [
          { lead: 'First answer', text: `Every trip gets its first answer within about ${scrapes} scrapes.` },
          {
            lead: 'Later checks',
            text: `After that a trip is checked again about every ${scrapes} to ${scrapes + 1} scrapes, the best deals in every scrape.`,
          },
        ]
  return [
    ...checks,
    {
      lead: 'Deal scores and alerts',
      text: `They need a price on ${plural(days, 'earlier day')}: most trips have one after about ${scrapes * days + 1} scrapes, none before day ${days + 1}.`,
    },
    { lead: 'Old prices', text: `A price that was not confirmed for ${formatDuration(settings.fare_ttl_hours)} disappears with the next scrape.` },
  ]
}
