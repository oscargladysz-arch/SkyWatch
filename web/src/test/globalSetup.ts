/**
 * Vitest global setup: writes the deterministic demo dataset the web tests read into
 * web/.test-data/ (gitignored), once per test run.
 *
 * Tests must never read web/public/data. Every scrape overwrites it with live data, which can lack
 * things the tests exercise (VERIFIED trips on the first days, a failed run, a trip of every status),
 * so CI would pass or fail depending on the latest scrape.
 */
import { execFileSync } from 'node:child_process'
import { fileURLToPath } from 'node:url'

const WEB_ROOT = fileURLToPath(new URL('../../', import.meta.url))

/**
 * Fixed clock and seed: same bundles on every machine and every run. contract.test.ts holds the numbers of trips and
 * date options that skywatch.trips gives for this day, and checks that the data has every case the tests look for.
 */
const TEST_DATA_NOW = '2026-12-08T07:17:42Z'
const TEST_DATA_SEED = '319'

export default function setup(): void {
  execFileSync(
    process.execPath,
    [
      `${WEB_ROOT}scripts/make-sample-data.mjs`,
      '--force',
      '--out',
      `${WEB_ROOT}.test-data`,
      '--now',
      TEST_DATA_NOW,
      '--seed',
      TEST_DATA_SEED,
    ],
    { stdio: 'inherit' },
  )
}
