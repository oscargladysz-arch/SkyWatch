import type { HealthStatus, ProviderStatus } from '../types/bundles'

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
  degraded: 'DEGRADED',
  error: 'ERROR',
  not_configured: 'ERROR',
  quota_exhausted: 'DEGRADED',
  disabled: 'NEUTRAL',
  skipped: 'NEUTRAL',
}

export const PROVIDER_LABEL: Readonly<Record<ProviderStatus, string>> = {
  ok: 'OK',
  degraded: 'Degraded',
  error: 'Error',
  not_configured: 'Not configured',
  quota_exhausted: 'Quota exhausted',
  disabled: 'Disabled',
  skipped: 'Skipped',
}
