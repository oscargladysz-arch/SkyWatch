/**
 * Vitest global setup: writes the deterministic demo dataset the web tests read into
 * web/.test-data/ (gitignored), once per test run.
 *
 * Tests must never read web/public/data. The scraper overwrites it with live data on every run,
 * and live data legitimately lacks things the tests exercise (no VERIFIED deals during the
 * 7-day warmup, NO_DATA nations), so CI would pass or fail depending on the latest scrape.
 */
import { execFileSync } from 'node:child_process'
import { fileURLToPath } from 'node:url'

const WEB_ROOT = fileURLToPath(new URL('../../', import.meta.url))

/** Fixed clock and seed: same bundles on every machine and every run. */
const TEST_DATA_NOW = '2026-11-29T18:02:07Z'
const TEST_DATA_SEED = '20261129'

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
