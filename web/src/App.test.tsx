import { act, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import App from './App'
import { clearNationCache } from './lib/data'
import { formatUtc } from './lib/format'
import { loadNation, loadSummary, loadTelemetry, masterIsoCodes, mustFindTrip } from './test/fixtures'

const summary = loadSummary()
const telemetry = loadTelemetry()

/** What the stubbed server answers for one file; the test bundle with HTTP 200 when left out. */
interface Reply {
  status?: number
  body?: unknown
  /** The answer waits for this promise. */
  after?: Promise<void>
}

function mockFetch(replies: { summary?: Reply; telemetry?: Reply } = {}) {
  const fn = vi.fn<typeof fetch>(async (input: RequestInfo | URL) => {
    const url = String(input)
    const answer = async (reply: Reply | undefined, body: unknown) => {
      await reply?.after
      const status = reply?.status ?? 200
      return { ok: status >= 200 && status < 300, status, json: async () => reply?.body ?? body } as unknown as Response
    }
    if (url.includes('summary.json')) return answer(replies.summary, summary)
    if (url.includes('telemetry.json')) return answer(replies.telemetry, telemetry)
    const m = /nations\/([A-Z]{2})\.json/.exec(url)
    if (m) return answer(undefined, loadNation(`${m[1]}.json`))
    return answer({ status: 404 }, {})
  })
  vi.stubGlobal('fetch', fn)
  return fn
}

/** Gives the window a width in px for media queries of the form "(width < 40rem)"; the returned function changes it. */
function stubWindowWidth(px: number): (px: number) => void {
  let width = px
  const listeners = new Set<() => void>()
  vi.stubGlobal('matchMedia', (query: string) => {
    const limit = /^\(width < (\d+)rem\)$/.exec(query)
    return {
      media: query,
      get matches() {
        return limit !== null && width < Number(limit[1]) * 16
      },
      addEventListener: (_type: string, listener: () => void) => listeners.add(listener),
      removeEventListener: (_type: string, listener: () => void) => listeners.delete(listener),
    }
  })
  return (next) =>
    act(() => {
      width = next
      for (const listener of listeners) listener()
    })
}

/** Whether the header, the directory and the globe, the page behind an open nation panel, are out of reach. */
const outOfReach = () =>
  [
    screen.getByRole('navigation', { name: 'Views' }),
    screen.getByRole('region', { name: 'Nations' }),
    screen.getByRole('region', { name: '3D deal globe' }),
  ].map((el) => el.closest('[inert]') !== null)
const skipLink = () => screen.queryByRole('link', { name: 'Skip to nation directory' })

beforeEach(() => window.history.replaceState(null, '', window.location.pathname))
afterEach(() => {
  vi.unstubAllGlobals()
  clearNationCache()
})

describe('App', () => {
  it('shows the header, the strip, one directory row per nation and the globe fallback', async () => {
    const fetchSpy = mockFetch()
    render(<App />)
    expect(await screen.findByTestId(`nation-row-${summary.nations[0].iso2}`)).toBeInTheDocument()
    expect(screen.getAllByTestId(/^nation-row-/)).toHaveLength(summary.nations.length)
    expect(summary.nations.map((n) => n.iso2).sort()).toEqual([...masterIsoCodes()].sort())

    const header = screen.getByRole('banner')
    expect(header).toHaveTextContent(
      `${summary.settings.origins.length} home airports · ${summary.stats.nations_total} nations · ${summary.stats.trips_total} trips`,
    )
    expect(within(header).getByText(formatUtc(summary.generated_at)).parentElement).toHaveTextContent(`Updated ${formatUtc(summary.generated_at)}`)
    const views = within(screen.getByRole('navigation', { name: 'Views' })).getAllByRole('link')
    expect(views.map((a) => [a.textContent, a.getAttribute('href')])).toEqual([
      ['Deal globe', '#globe'],
      ['What SkyWatch looks for', '#looks-for'],
      ['Telemetry & Health', '#telemetry'],
    ])
    expect(views[0]).toHaveAttribute('aria-current', 'page')
    expect(screen.getByRole('button', { name: 'Refresh data now' })).toHaveAttribute(
      'title',
      'Refresh data now (it refreshes by itself every 10 minutes)',
    )
    expect(document.title).toBe('SkyWatch · Flight deal monitor')

    // The DEMO / MOCK banner is present exactly when the bundles are not live.
    expect(screen.queryAllByText(/^(DEMO|MOCK) DATA$/)).toHaveLength(summary.mode === 'live' ? 0 : 1)
    expect(screen.getByRole('region', { name: 'Pipeline telemetry' })).toBeInTheDocument()
    // jsdom has no WebGL: the globe degrades to its fallback, the rest keeps working.
    expect(screen.getByTestId('deal-globe-fallback')).toHaveTextContent('3D globe unavailable')
    expect(fetchSpy.mock.calls.some(([u]) => /summary\.json\?v=\d+/.test(String(u)))).toBe(true)
    expect(fetchSpy.mock.calls.some(([u]) => /telemetry\.json\?v=\d+/.test(String(u)))).toBe(true)
  })

  it('opens #/nation/is with one trip row per trip, and Escape closes it', async () => {
    const user = userEvent.setup()
    mockFetch()
    window.location.hash = '#/nation/is'
    render(<App />)
    // The panel renders its header from the summary at once and its city cards after the nation file arrives.
    const detail = await screen.findByTestId('nation-detail-IS')
    const iceland = loadNation('IS.json')
    for (const city of iceland.cities) {
      const card = await within(detail).findByTestId(`city-card-${city.code}`)
      expect(within(card).getAllByTestId(/^trip-row-/)).toHaveLength(city.trips.length)
    }
    expect(document.title).toBe(`${iceland.nation.name} · SkyWatch`)
    await user.keyboard('{Escape}')
    await waitFor(() => expect(screen.queryByTestId('nation-detail-IS')).not.toBeInTheDocument())
    expect(document.title).toBe('SkyWatch · Flight deal monitor')
  })

  it('opens the Telemetry & Health view from #telemetry', async () => {
    mockFetch()
    window.location.hash = '#telemetry'
    render(<App />)
    expect(await screen.findByTestId('telemetry-view', undefined, { timeout: 15_000 })).toBeInTheDocument()
    expect(screen.queryByTestId(/^nation-row-/)).not.toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'Telemetry & Health' })).toHaveAttribute('aria-current', 'page')
    expect(document.title).toBe('Telemetry & Health · SkyWatch')
  })

  it('keeps the other views when What SkyWatch looks for cannot show the data', async () => {
    const log = vi.spyOn(console, 'error').mockImplementation(() => {})
    mockFetch({ summary: { body: { ...summary, calendar: { ...summary.calendar, breaks: null } } } })
    window.location.hash = '#looks-for'
    render(<App />)
    const alert = await screen.findByRole('alert')
    expect(alert).toHaveTextContent('Could not load What SkyWatch looks for')
    expect(alert).toHaveTextContent('The other views keep working.')
    await userEvent.click(screen.getByRole('link', { name: 'Deal globe' }))
    expect(await screen.findByTestId(`nation-row-${summary.nations[0].iso2}`)).toBeInTheDocument()
    log.mockRestore()
  })

  it('opens What SkyWatch looks for from #looks-for', async () => {
    mockFetch()
    window.location.hash = '#looks-for'
    render(<App />)
    expect(await screen.findByRole('heading', { name: 'What SkyWatch looks for' })).toBeInTheDocument()
    expect(screen.queryByTestId(/^nation-row-/)).not.toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'What SkyWatch looks for' })).toHaveAttribute('aria-current', 'page')
    expect(document.title).toBe('What SkyWatch looks for · SkyWatch')
  })

  it('starts a new view at the top when the page itself scrolls, and leaves a nation change alone', async () => {
    const user = userEvent.setup()
    mockFetch()
    const scrollTo = vi.fn<(x: number, y: number) => void>()
    vi.stubGlobal('scrollTo', scrollTo)
    vi.stubGlobal('scrollY', 900)
    render(<App />)
    await user.click(within(await screen.findByTestId(`nation-row-${summary.nations[0].iso2}`)).getByRole('link'))
    await screen.findByTestId(`nation-detail-${summary.nations[0].iso2}`)
    expect(scrollTo).not.toHaveBeenCalled()
    await user.click(screen.getByRole('link', { name: 'What SkyWatch looks for' }))
    await screen.findByRole('heading', { name: 'What SkyWatch looks for' })
    expect(scrollTo).toHaveBeenCalledExactlyOnceWith(0, 0)
  })

  it('says No data yet when summary.json answers 404, and checks again', async () => {
    const user = userEvent.setup()
    mockFetch({ summary: { status: 404 } })
    render(<App />)
    expect(await screen.findByRole('heading', { name: 'No data yet' })).toBeInTheDocument()
    expect(
      screen.getByText('SkyWatch has not published any prices here yet. The first scrape writes them. This page checks again every 10 minutes.'),
    ).toBeInTheDocument()
    mockFetch()
    await user.click(screen.getByRole('button', { name: 'Check now' }))
    expect(await screen.findByTestId(`nation-row-${summary.nations[0].iso2}`)).toBeInTheDocument()
  })

  it('says Data is being upgraded for a summary.json of schema_version 1, and shows nothing else', async () => {
    mockFetch({ summary: { body: { ...summary, schema_version: 1 } } })
    render(<App />)
    expect(await screen.findByRole('heading', { name: 'Data is being upgraded' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Check now' })).toBeInTheDocument()
    expect(screen.queryByRole('banner')).not.toBeInTheDocument()
    expect(screen.queryByRole('region', { name: 'Pipeline telemetry' })).not.toBeInTheDocument()
    expect(screen.queryByTestId(/^nation-row-/)).not.toBeInTheDocument()
    expect(screen.getAllByRole('button')).toHaveLength(1)
  })

  it('shows the HTTP error of summary.json with Try again', async () => {
    const user = userEvent.setup()
    mockFetch({ summary: { status: 500 } })
    render(<App />)
    const alert = await screen.findByRole('alert')
    expect(within(alert).getByRole('heading', { name: 'Could not load SkyWatch data' })).toBeInTheDocument()
    expect(alert).toHaveTextContent('Loading summary.json failed with HTTP 500')
    mockFetch()
    await user.click(within(alert).getByRole('button', { name: 'Try again' }))
    expect(await screen.findByTestId(`nation-row-${summary.nations[0].iso2}`)).toBeInTheDocument()
  })

  it('keeps the data when a refresh fails, and asks for a reload when the format changes', async () => {
    const user = userEvent.setup()
    mockFetch()
    render(<App />)
    const firstRow = `nation-row-${summary.nations[0].iso2}`
    expect(await screen.findByTestId(firstRow)).toBeInTheDocument()
    expect(screen.queryByText('Refresh failed; showing the previous data.')).not.toBeInTheDocument()

    mockFetch({ summary: { status: 500 } })
    await user.click(screen.getByRole('button', { name: 'Refresh data now' }))
    expect(await screen.findByText('Refresh failed; showing the previous data.')).toBeInTheDocument()
    expect(screen.getByTestId(firstRow)).toBeInTheDocument()

    mockFetch({ summary: { body: { ...summary, schema_version: 1 } } })
    await user.click(screen.getByRole('button', { name: 'Refresh data now' }))
    expect(await screen.findByText('The data format changed. Reload the page.')).toBeInTheDocument()
    expect(screen.queryByText('Refresh failed; showing the previous data.')).not.toBeInTheDocument()
    expect(screen.getByTestId(firstRow)).toBeInTheDocument()
    const reload = vi.fn<() => void>()
    vi.stubGlobal('location', { ...window.location, reload })
    await user.click(screen.getByRole('button', { name: 'Reload' }))
    expect(reload).toHaveBeenCalledOnce()
    vi.unstubAllGlobals()

    mockFetch()
    await user.click(screen.getByRole('button', { name: 'Refresh data now' }))
    await waitFor(() => expect(screen.queryByText('The data format changed. Reload the page.')).not.toBeInTheDocument())
  })

  it('says so when only the refresh of telemetry.json fails, and keeps the telemetry', async () => {
    const user = userEvent.setup()
    mockFetch()
    render(<App />)
    const strip = await screen.findByRole('region', { name: 'Pipeline telemetry' })
    expect(await within(strip).findByText('Last scrape')).toBeInTheDocument()

    mockFetch({ telemetry: { status: 500 } })
    await user.click(screen.getByRole('button', { name: 'Refresh data now' }))
    expect(await screen.findByText('Refresh failed; showing the previous data.')).toBeInTheDocument()
    expect(within(strip).getByText('Last scrape')).toBeInTheDocument()

    mockFetch({ telemetry: { body: { ...telemetry, schema_version: 1 } } })
    await user.click(screen.getByRole('button', { name: 'Refresh data now' }))
    expect(await screen.findByText('The data format changed. Reload the page.')).toBeInTheDocument()

    mockFetch()
    await user.click(screen.getByRole('button', { name: 'Refresh data now' }))
    await waitFor(() => expect(screen.queryByText('The data format changed. Reload the page.')).not.toBeInTheDocument())
    expect(screen.queryByText('Refresh failed; showing the previous data.')).not.toBeInTheDocument()
  })

  it('shows the prices while telemetry.json is still on its way', async () => {
    let arrive: () => void = () => {}
    mockFetch({ telemetry: { after: new Promise((resolve) => (arrive = resolve)) } })
    render(<App />)
    expect(await screen.findByTestId(`nation-row-${summary.nations[0].iso2}`)).toBeInTheDocument()
    const strip = screen.getByRole('region', { name: 'Pipeline telemetry' })
    expect(within(strip).getAllByText('Loading…').length).toBeGreaterThan(0)
    arrive()
    await waitFor(() => expect(within(strip).queryAllByText('Loading…')).toHaveLength(0))
    expect(within(strip).queryByText('Telemetry unavailable')).not.toBeInTheDocument()
  })

  it('works from the summary alone when telemetry.json fails', async () => {
    mockFetch({ telemetry: { status: 500 } })
    render(<App />)
    expect(await screen.findByTestId(`nation-row-${summary.nations[0].iso2}`)).toBeInTheDocument()
    const strip = screen.getByRole('region', { name: 'Pipeline telemetry' })
    expect(await within(strip).findByText('Telemetry unavailable')).toBeInTheDocument()
    expect(strip).toHaveTextContent(`${summary.stats.trips_with_fares} of ${summary.stats.trips_total}`)
    // The strip says it; the header speaks only of data that stays on screen.
    expect(screen.queryByText('Refresh failed; showing the previous data.')).not.toBeInTheDocument()
  })

  it('tells the nation panel how many scrapes a round takes, by the newest telemetry and without one', async () => {
    const { nation, trip } = mustFindTrip('trip that was not checked yet', (t) => t.no_data_reason === 'not_checked')
    if (telemetry.lookups === null) throw new Error('the sample telemetry has no lookups')
    const fourPerTrip = { ...telemetry, lookups: { ...telemetry.lookups, attempted: 400, trips_checked: 100 } }
    // Without telemetry a trip counts as two searches.
    for (const [reply, perTrip] of [[{ body: fourPerTrip }, 4], [{ status: 500 }, 2]] as const) {
      mockFetch({ telemetry: reply })
      window.location.hash = `#nation/${nation.nation.iso2}`
      const { unmount } = render(<App />)
      const row = await screen.findByTestId(`trip-row-${trip.key}`)
      const scrapes = Math.ceil((summary.stats.trips_total * perTrip) / summary.settings.searches_per_scrape)
      await waitFor(() => expect(row).toHaveTextContent(`SkyWatch gets to every trip within about ${scrapes} scrapes.`))
      unmount()
    }
  })

  it('takes the page behind a full-screen nation panel out of reach on a phone', async () => {
    const user = userEvent.setup()
    mockFetch()
    stubWindowWidth(639)
    render(<App />)
    const row = within(await screen.findByTestId('nation-row-IS')).getByRole('link')
    expect(outOfReach()).toEqual([false, false, false])
    expect(skipLink()).toBeInTheDocument()

    await user.click(row)
    const panel = await screen.findByTestId('nation-detail-IS')
    expect(outOfReach()).toEqual([true, true, true])
    expect(panel.closest('[inert]')).toBeNull()
    expect(skipLink()).not.toBeInTheDocument()
    await user.keyboard('/')
    expect(screen.getByRole('searchbox')).not.toHaveFocus()

    // The focus returns to the row, which must be reachable again by then.
    const reachable: boolean[] = []
    row.addEventListener('focus', () => reachable.push(row.closest('[inert]') === null))
    await user.click(screen.getByRole('button', { name: 'Close nation details (Esc)' }))
    await waitFor(() => expect(row).toHaveFocus())
    expect(reachable).toEqual([true])
    expect(outOfReach()).toEqual([false, false, false])
  })

  it('leaves the page beside a nation panel usable from 640 px on', async () => {
    const user = userEvent.setup()
    mockFetch()
    stubWindowWidth(640)
    window.location.hash = '#nation/IS'
    render(<App />)
    await screen.findByTestId('nation-detail-IS')
    expect(outOfReach()).toEqual([false, false, false])
    expect(skipLink()).toBeInTheDocument()
    await user.keyboard('/')
    expect(screen.getByRole('searchbox')).toHaveFocus()
  })

  it('follows a window that crosses 640 px while the nation panel is open', async () => {
    mockFetch()
    const resize = stubWindowWidth(1000)
    window.location.hash = '#nation/IS'
    render(<App />)
    const panel = await screen.findByTestId('nation-detail-IS')
    expect(outOfReach()).toEqual([false, false, false])

    resize(639)
    expect(outOfReach()).toEqual([true, true, true])
    expect(panel.closest('[inert]')).toBeNull()
    expect(skipLink()).not.toBeInTheDocument()

    resize(640)
    expect(outOfReach()).toEqual([false, false, false])
    expect(skipLink()).toBeInTheDocument()
    expect(screen.getByTestId('nation-detail-IS')).toBe(panel)
  })
})
