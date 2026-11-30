import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'
import App from './App'
import { clearNationCache } from './lib/data'
import { loadNation, loadSummary, loadTelemetry } from './test/fixtures'

const summary = loadSummary()
const telemetry = loadTelemetry()

function mockFetch(fail: { summary?: boolean } = {}) {
  const fn = vi.fn<typeof fetch>(async (input: RequestInfo | URL) => {
    const url = String(input)
    const json = (body: unknown, status = 200) =>
      ({ ok: status < 400, status, json: async () => body }) as unknown as Response
    if (url.includes('summary.json')) return fail.summary ? json({}, 404) : json(summary)
    if (url.includes('telemetry.json')) return json(telemetry)
    const m = /nations\/([A-Z]{2})\.json/.exec(url)
    if (m) return json(loadNation(`${m[1]}.json`))
    return json({}, 404)
  })
  vi.stubGlobal('fetch', fn)
  return fn
}

afterEach(() => {
  vi.unstubAllGlobals()
  clearNationCache()
})

describe('App', () => {
  it('loads summary + telemetry, shows the demo banner, strip, directory and globe fallback', async () => {
    const fetchSpy = mockFetch()
    render(<App />)
    expect(await screen.findByTestId('nation-row-JP')).toBeInTheDocument()
    expect(screen.getAllByTestId(/^nation-row-/)).toHaveLength(167)
    // The DEMO / MOCK banner is present exactly when the export is not live.
    expect(screen.queryAllByText(/^(DEMO|MOCK) DATA$/)).toHaveLength(summary.mode === 'live' ? 0 : 1)
    expect(screen.getByRole('region', { name: 'Pipeline telemetry' })).toBeInTheDocument()
    // jsdom has no WebGL: the globe degrades to its fallback, the rest keeps working.
    expect(screen.getByTestId('deal-globe-fallback')).toHaveTextContent('3D globe unavailable')
    // Cache-busting query param on the startup loads.
    expect(fetchSpy.mock.calls.some(([u]) => /summary\.json\?v=\d+/.test(String(u)))).toBe(true)
  })

  it('deep link #nation/{ISO2} opens the drill-down with a gateway note', async () => {
    mockFetch()
    window.location.hash = '#nation/MC'
    render(<App />)
    const detail = await screen.findByTestId('nation-detail-MC')
    expect(within(detail).getByText('No airport.')).toBeInTheDocument()
    const card = within(detail).getAllByTestId(/^city-card-/)[0]
    expect(within(card).getAllByTestId(/^airport-row-/)).toHaveLength(6)
  })

  it('accepts #/nation/{ISO2}, and Escape closes the drill-down', async () => {
    const user = userEvent.setup()
    mockFetch()
    window.location.hash = '#/nation/jp'
    render(<App />)
    expect(await screen.findByTestId('nation-detail-JP')).toBeInTheDocument()
    await user.keyboard('{Escape}')
    await waitFor(() => expect(screen.queryByTestId('nation-detail-JP')).not.toBeInTheDocument())
  })

  it('opens the Telemetry & Health view from #telemetry', async () => {
    mockFetch()
    window.location.hash = '#telemetry'
    render(<App />)
    expect(await screen.findByTestId('telemetry-view')).toBeInTheDocument()
  })

  it('explains a failed summary.json load and retries', async () => {
    const fetchSpy = mockFetch({ summary: true })
    render(<App />)
    expect(await screen.findByRole('alert')).toHaveTextContent('HTTP 404')
    mockFetch()
    await userEvent.setup().click(screen.getByRole('button', { name: /try again/i }))
    expect(await screen.findByTestId('nation-row-JP')).toBeInTheDocument()
    expect(fetchSpy).toHaveBeenCalled()
  })
})
