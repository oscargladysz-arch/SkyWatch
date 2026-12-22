/**
 * Data layer (ARCHITECTURE.md §10.1): summary.json + telemetry.json load at startup and
 * refresh every 10 minutes with a cache-busting query param. Nation bundles load lazily
 * and are cached per export (keyed by summary.generated_at). Every file must be a JSON
 * object with schema_version 2; anything else fails with a DataError whose kind picks the page state.
 */
import { useCallback, useEffect, useState } from 'react'
import type { NationBundle, SummaryBundle, TelemetryDoc } from '../types/bundles'

export const REFRESH_MS = 10 * 60 * 1000

/** The schema_version of every file this dashboard reads (§9). */
const SCHEMA_VERSION = 2

/** Base URL of the exported bundles; relative so the site works under any Pages path. */
export const DATA_BASE = `${import.meta.env.BASE_URL}data/`

/**
 * Why a file could not be used: missing (HTTP 404), upgrade (another schema_version), http (another
 * HTTP error), network (no answer) or json (not a JSON object).
 */
export type DataErrorKind = 'missing' | 'upgrade' | 'http' | 'network' | 'json'

export class DataError extends Error {
  readonly path: string
  readonly kind: DataErrorKind
  readonly status: number | null

  constructor(path: string, kind: DataErrorKind, status: number | null, message: string) {
    super(message)
    this.name = 'DataError'
    this.path = path
    this.kind = kind
    this.status = status
  }
}

export function dataUrl(path: string, version?: string | number | null): string {
  const url = `${DATA_BASE}${path}`
  return version === undefined || version === null ? url : `${url}?v=${encodeURIComponent(String(version))}`
}

function isAbortError(err: unknown): boolean {
  return err instanceof DOMException && err.name === 'AbortError'
}

/** Fetch a data file and check it: a JSON object whose schema_version is 2. An abort rethrows the AbortError. */
export async function fetchJson<T>(path: string, version?: string | number | null, signal?: AbortSignal): Promise<T> {
  let res: Response
  try {
    res = await fetch(dataUrl(path, version), { signal, cache: 'no-cache' })
  } catch (err) {
    if (isAbortError(err)) throw err
    throw new DataError(path, 'network', null, `Network error while loading ${path}`)
  }
  if (!res.ok) {
    const kind = res.status === 404 ? 'missing' : 'http'
    throw new DataError(path, kind, res.status, `Loading ${path} failed with HTTP ${res.status}`)
  }
  let body: unknown
  try {
    body = await res.json()
  } catch (err) {
    if (isAbortError(err)) throw err
    throw new DataError(path, 'json', res.status, `${path} is not valid JSON`)
  }
  if (typeof body !== 'object' || body === null || Array.isArray(body)) {
    throw new DataError(path, 'json', res.status, `${path} is not a JSON object`)
  }
  const found: unknown = (body as { schema_version?: unknown }).schema_version
  if (found !== SCHEMA_VERSION) {
    const what = found === undefined ? 'no schema_version' : `schema_version ${JSON.stringify(found)}`
    throw new DataError(path, 'upgrade', res.status, `${path} has ${what}; this dashboard reads version ${SCHEMA_VERSION}`)
  }
  return body as T
}

export interface DashboardData {
  summary: SummaryBundle | null
  telemetry: TelemetryDoc | null
  summaryError: DataError | null
  telemetryError: DataError | null
  /** True until the first summary load settles. */
  loading: boolean
  /** True while a background refresh is in flight (previous data stays on screen). */
  refreshing: boolean
  lastLoadedAt: number | null
  reload: () => void
}

function asDataError(path: string, err: unknown): DataError {
  if (err instanceof DataError) return err
  return new DataError(path, 'network', null, err instanceof Error ? err.message : `Could not load ${path}`)
}

export function useDashboardData(refreshMs: number = REFRESH_MS): DashboardData {
  const [summary, setSummary] = useState<SummaryBundle | null>(null)
  const [telemetry, setTelemetry] = useState<TelemetryDoc | null>(null)
  const [summaryError, setSummaryError] = useState<DataError | null>(null)
  const [telemetryError, setTelemetryError] = useState<DataError | null>(null)
  const [lastLoadedAt, setLastLoadedAt] = useState<number | null>(null)
  // Each reload bumps `token`; `settled` records the last token for which both files were answered.
  const [token, setToken] = useState(0)
  const [settled, setSettled] = useState(-1)

  useEffect(() => {
    const controller = new AbortController()
    const { signal } = controller
    const bust = Date.now()
    // Each file counts as soon as it is answered, so a slow telemetry.json does not hold back the prices. A failed
    // refresh keeps the previous data on screen; the error's kind tells App which state to show.
    const summaryDone = fetchJson<SummaryBundle>('summary.json', bust, signal)
      .then(
        (value): [SummaryBundle | null, DataError | null] => [value, null],
        (err: unknown): [SummaryBundle | null, DataError | null] => [null, asDataError('summary.json', err)],
      )
      .then(([value, error]) => {
        if (signal.aborted) return
        if (value !== null) setSummary(value)
        setSummaryError(error)
        setLastLoadedAt(Date.now())
      })
    const telemetryDone = fetchJson<TelemetryDoc>('telemetry.json', bust, signal)
      .then(
        (value): [TelemetryDoc | null, DataError | null] => [value, null],
        (err: unknown): [TelemetryDoc | null, DataError | null] => [null, asDataError('telemetry.json', err)],
      )
      .then(([value, error]) => {
        if (signal.aborted) return
        if (value !== null) setTelemetry(value)
        setTelemetryError(error)
      })
    void Promise.all([summaryDone, telemetryDone]).then(() => {
      if (!signal.aborted) setSettled(token)
    })
    return () => controller.abort()
  }, [token])

  useEffect(() => {
    const id = window.setInterval(() => setToken((t) => t + 1), refreshMs)
    return () => window.clearInterval(id)
  }, [refreshMs])

  const reload = useCallback(() => setToken((t) => t + 1), [])

  return {
    summary,
    telemetry,
    summaryError,
    telemetryError,
    loading: lastLoadedAt === null,
    refreshing: settled !== token,
    lastLoadedAt,
    reload,
  }
}

// ---------------------------------------------------------------- nation bundles (lazy + cached)

const nationCache = new Map<string, Promise<NationBundle>>()

/** Fetch (once per export version) the drill-down bundle for a nation. */
export function loadNation(iso2: string, version: string | null): Promise<NationBundle> {
  const key = `${iso2}@${version ?? ''}`
  let p = nationCache.get(key)
  if (!p) {
    p = fetchJson<NationBundle>(`nations/${iso2}.json`, version)
    nationCache.set(key, p)
    // Failed loads must not poison the cache; the next attempt refetches.
    p.catch(() => nationCache.delete(key))
  }
  return p
}

export function clearNationCache(): void {
  nationCache.clear()
}

export interface NationState {
  bundle: NationBundle | null
  error: DataError | null
  loading: boolean
  retry: () => void
}

export function useNationBundle(iso2: string | null, version: string | null): NationState {
  const [state, setState] = useState<{
    key: string
    iso2: string | null
    bundle: NationBundle | null
    error: DataError | null
  }>({ key: '', iso2: null, bundle: null, error: null })
  const [attempt, setAttempt] = useState(0)
  const key = iso2 ? `${iso2}@${version ?? ''}#${attempt}` : ''

  useEffect(() => {
    if (!iso2) return
    let cancelled = false
    loadNation(iso2, version).then(
      (bundle) => !cancelled && setState({ key, iso2, bundle, error: null }),
      (err: unknown) =>
        !cancelled && setState({ key, iso2, bundle: null, error: asDataError(`nations/${iso2}.json`, err) }),
    )
    return () => {
      cancelled = true
    }
  }, [iso2, version, key])

  const retry = useCallback(() => setAttempt((a) => a + 1), [])
  const current = state.key === key
  // While a newer export of the same nation loads, keep showing the previous bundle.
  const keepFrame = !current && state.iso2 === iso2 && state.bundle !== null
  return {
    bundle: current || keepFrame ? state.bundle : null,
    error: current ? state.error : null,
    loading: Boolean(iso2) && !current,
    retry,
  }
}
