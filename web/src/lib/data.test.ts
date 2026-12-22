import { act, renderHook, waitFor } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { loadNation as readNation, loadSummary, loadTelemetry } from '../test/fixtures'
import { DATA_BASE, DataError, clearNationCache, dataUrl, fetchJson, loadNation, useDashboardData, useNationBundle } from './data'

type Reply = { status?: number; body?: unknown; badJson?: boolean } | 'reject' | 'abort'

const summary = loadSummary()
const telemetry = loadTelemetry()
const iceland = readNation('IS.json')

/** Stub fetch with a reply per path (the URL without DATA_BASE and the query); returns the mock. */
function stubFetch(reply: (path: string) => Reply) {
  const mock = vi.fn<typeof fetch>(async (input: RequestInfo | URL) => {
    const path = String(input).slice(DATA_BASE.length).split('?')[0]
    const r = reply(path)
    if (r === 'reject') throw new TypeError('Failed to fetch')
    if (r === 'abort') throw new DOMException('The operation was aborted.', 'AbortError')
    const status = r.status ?? 200
    const json = async (): Promise<unknown> => {
      if (r.badJson) throw new SyntaxError('Unexpected token < in JSON at position 0')
      return r.body
    }
    return { ok: status >= 200 && status < 300, status, json } as unknown as Response
  })
  vi.stubGlobal('fetch', mock)
  return mock
}

const requested = (mock: ReturnType<typeof stubFetch>) => mock.mock.calls.map(([input]) => String(input))

afterEach(() => {
  vi.unstubAllGlobals()
  clearNationCache()
})

describe('fetchJson', () => {
  it('passes a JSON object with schema_version 2', async () => {
    const mock = stubFetch(() => ({ body: summary }))
    await expect(fetchJson('summary.json', 123)).resolves.toEqual(summary)
    expect(requested(mock)).toEqual([`${DATA_BASE}summary.json?v=123`])
    expect(mock.mock.calls[0][1]).toMatchObject({ cache: 'no-cache' })
  })

  it('gives kind upgrade for another schema_version, or none', async () => {
    stubFetch(() => ({ body: { ...summary, schema_version: 1 } }))
    const err = fetchJson('summary.json')
    await expect(err).rejects.toBeInstanceOf(DataError)
    await expect(err).rejects.toMatchObject({ kind: 'upgrade', path: 'summary.json', status: 200 })
    await expect(err).rejects.toThrow('summary.json has schema_version 1; this dashboard reads version 2')
    stubFetch(() => ({ body: { mode: 'demo' } }))
    await expect(fetchJson('summary.json')).rejects.toMatchObject({ kind: 'upgrade', message: expect.stringContaining('no schema_version') })
    stubFetch(() => ({ body: { schema_version: '2' } }))
    await expect(fetchJson('summary.json')).rejects.toMatchObject({ kind: 'upgrade' })
  })

  it('gives kind missing for HTTP 404 and http for other HTTP errors', async () => {
    stubFetch(() => ({ status: 404 }))
    await expect(fetchJson('summary.json')).rejects.toMatchObject({
      kind: 'missing', status: 404, message: 'Loading summary.json failed with HTTP 404',
    })
    stubFetch(() => ({ status: 500 }))
    await expect(fetchJson('summary.json')).rejects.toMatchObject({
      kind: 'http', status: 500, message: 'Loading summary.json failed with HTTP 500',
    })
  })

  it('gives kind network when fetch rejects', async () => {
    stubFetch(() => 'reject')
    await expect(fetchJson('telemetry.json')).rejects.toMatchObject({
      kind: 'network', status: null, path: 'telemetry.json', message: 'Network error while loading telemetry.json',
    })
  })

  it('gives kind json for a body that is not JSON or not an object', async () => {
    stubFetch(() => ({ badJson: true }))
    await expect(fetchJson('summary.json')).rejects.toMatchObject({ kind: 'json', message: 'summary.json is not valid JSON' })
    for (const body of [null, [summary], 'summary', 2]) {
      stubFetch(() => ({ body }))
      await expect(fetchJson('summary.json')).rejects.toMatchObject({ kind: 'json', message: 'summary.json is not a JSON object' })
    }
  })

  it('rethrows an abort as it is', async () => {
    stubFetch(() => 'abort')
    const err = fetchJson('summary.json')
    await expect(err).rejects.toMatchObject({ name: 'AbortError' })
    await expect(err).rejects.not.toBeInstanceOf(DataError)
  })

  it('builds cache-busting URLs under the data base', () => {
    expect(dataUrl('summary.json')).toBe(`${DATA_BASE}summary.json`)
    expect(dataUrl('nations/IS.json', '2026-12-08T07:17:42Z')).toBe(`${DATA_BASE}nations/IS.json?v=2026-12-08T07%3A17%3A42Z`)
  })
})

describe('nation bundles', () => {
  it('load once per export version', async () => {
    const mock = stubFetch(() => ({ body: iceland }))
    await expect(loadNation('IS', 'a')).resolves.toEqual(iceland)
    await expect(loadNation('IS', 'a')).resolves.toEqual(iceland)
    expect(mock).toHaveBeenCalledTimes(1)
    await loadNation('IS', 'b')
    expect(requested(mock)).toEqual([`${DATA_BASE}nations/IS.json?v=a`, `${DATA_BASE}nations/IS.json?v=b`])
  })

  it('refetch after a failed load', async () => {
    let status = 500
    const mock = stubFetch(() => ({ status, body: iceland }))
    await expect(loadNation('IS', 'a')).rejects.toMatchObject({ kind: 'http' })
    status = 200
    await expect(loadNation('IS', 'a')).resolves.toEqual(iceland)
    expect(mock).toHaveBeenCalledTimes(2)
  })

  it('report a file in another format as an upgrade', async () => {
    stubFetch(() => ({ body: { ...iceland, schema_version: 1 } }))
    const { result } = renderHook(() => useNationBundle('IS', summary.generated_at))
    await waitFor(() => expect(result.current.loading).toBe(false))
    expect(result.current.bundle).toBeNull()
    expect(result.current.error?.kind).toBe('upgrade')
  })

  it('give the bundle to the drill-down', async () => {
    stubFetch(() => ({ body: iceland }))
    const { result } = renderHook(() => useNationBundle('IS', summary.generated_at))
    await waitFor(() => expect(result.current.loading).toBe(false))
    expect(result.current.bundle).toEqual(iceland)
    expect(result.current.error).toBeNull()
  })
})

describe('a change of the nation', () => {
  it.each([['its data', 200], ['its error', 404]])('drops the last nation, %s included, while the next file loads', async (_, status) => {
    const answer = { ok: status === 200, status, json: async () => iceland } as unknown as Response
    vi.stubGlobal('fetch', vi.fn<typeof fetch>((url) => (String(url).includes('IS.json') ? Promise.resolve(answer) : new Promise(() => {}))))
    const { result, rerender } = renderHook(({ iso2 }) => useNationBundle(iso2, 'a'), { initialProps: { iso2: 'IS' } })
    await waitFor(() => expect(result.current.loading).toBe(false))
    expect([result.current.bundle, result.current.error].filter(Boolean)).toHaveLength(1)
    rerender({ iso2: 'NL' })
    expect(result.current).toMatchObject({ bundle: null, error: null, loading: true })
  })
})

describe('useDashboardData', () => {
  const HOUR = 3_600_000

  it('loads both files again every ten minutes', () => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] })
    const mock = stubFetch((path) => ({ body: path === 'summary.json' ? summary : telemetry }))
    const { unmount } = renderHook(() => useDashboardData())
    act(() => void vi.advanceTimersByTime(10 * 60_000 - 1))
    expect(mock).toHaveBeenCalledTimes(2)
    act(() => void vi.advanceTimersByTime(1))
    expect(mock).toHaveBeenCalledTimes(4)
    unmount()
    vi.useRealTimers()
  })

  it('loads summary.json and telemetry.json with ?v=', async () => {
    const mock = stubFetch((path) => ({ body: path === 'summary.json' ? summary : telemetry }))
    const { result } = renderHook(() => useDashboardData(HOUR))
    expect(result.current.loading).toBe(true)
    await waitFor(() => expect(result.current.loading).toBe(false))
    expect(result.current.summary).toEqual(summary)
    expect(result.current.telemetry).toEqual(telemetry)
    expect(result.current.summaryError).toBeNull()
    expect(requested(mock).every((url) => /\.json\?v=\d+$/.test(url))).toBe(true)
  })

  it('gives the summary at once when telemetry.json takes longer', async () => {
    let arrive: () => void = () => {}
    const late = new Promise<void>((resolve) => (arrive = resolve))
    vi.stubGlobal(
      'fetch',
      vi.fn<typeof fetch>(async (input: RequestInfo | URL) => {
        const isSummary = String(input).includes('summary.json')
        if (!isSummary) await late
        return { ok: true, status: 200, json: async () => (isSummary ? summary : telemetry) } as unknown as Response
      }),
    )
    const { result } = renderHook(() => useDashboardData(HOUR))
    await waitFor(() => expect(result.current.loading).toBe(false))
    expect(result.current.summary).toEqual(summary)
    expect(result.current.telemetry).toBeNull()
    expect(result.current.telemetryError).toBeNull()
    expect(result.current.refreshing).toBe(true)
    act(() => arrive())
    await waitFor(() => expect(result.current.refreshing).toBe(false))
    expect(result.current.telemetry).toEqual(telemetry)
  })

  it('reports kind missing when summary.json answers 404 on the first load', async () => {
    stubFetch((path) => (path === 'summary.json' ? { status: 404 } : { body: telemetry }))
    const { result } = renderHook(() => useDashboardData(HOUR))
    await waitFor(() => expect(result.current.loading).toBe(false))
    expect(result.current.summary).toBeNull()
    expect(result.current.summaryError?.kind).toBe('missing')
    expect(result.current.telemetry).toEqual(telemetry)
  })

  it('keeps the previous data when a refresh fails, with the kind of the failure', async () => {
    let failing = false
    stubFetch((path) => {
      if (!failing) return { body: path === 'summary.json' ? summary : telemetry }
      return path === 'summary.json' ? { body: { ...summary, schema_version: 1 } } : { status: 500 }
    })
    const { result } = renderHook(() => useDashboardData(HOUR))
    await waitFor(() => expect(result.current.summary).not.toBeNull())
    failing = true
    act(() => result.current.reload())
    await waitFor(() => expect(result.current.summaryError).not.toBeNull())
    expect(result.current.summary).toEqual(summary)
    expect(result.current.summaryError?.kind).toBe('upgrade')
    expect(result.current.telemetry).toEqual(telemetry)
    expect(result.current.telemetryError?.kind).toBe('http')
    expect(result.current.refreshing).toBe(false)
  })
})
