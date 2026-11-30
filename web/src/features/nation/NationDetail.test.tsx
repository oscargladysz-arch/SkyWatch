import { render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { loadNation, loadSummary, masterIsoCodes, nationFiles } from '../../test/fixtures'
import { NationDetail } from './NationDetail'

const summary = loadSummary()
const ORIGINS = summary.settings.origins
const originNames = Object.fromEntries(summary.origins.map((o) => [o.iata, `${o.iata} · ${o.short_name}`]))
const files = nationFiles()

describe('nation bundles on disk', () => {
  it('there is exactly one bundle per nation (167 files)', () => {
    expect(files).toHaveLength(167)
    expect(files.map((f) => f.replace('.json', '')).sort()).toEqual([...masterIsoCodes()].sort())
  })
})

describe.each(files)('drill-down renders %s', (file) => {
  let errorSpy: ReturnType<typeof vi.spyOn>
  beforeEach(() => {
    errorSpy = vi.spyOn(console, 'error')
  })
  afterEach(() => {
    errorSpy.mockRestore()
  })

  it('shows the header and every city with exactly 6 airport rows', () => {
    const bundle = loadNation(file)
    const iso = bundle.nation.iso2
    expect(file).toBe(`${iso}.json`)
    expect(bundle.cities.length).toBeGreaterThanOrEqual(1)

    render(
      <NationDetail
        bundle={bundle}
        originNames={originNames}
        requiredDays={summary.settings.min_baseline_days}
        focusedCity={null}
        onToggleCity={() => {}}
      />,
    )

    const root = screen.getByTestId(`nation-detail-${iso}`)
    expect(within(root).getByRole('heading', { level: 2, name: bundle.nation.name })).toBeInTheDocument()
    expect(within(root).getAllByTestId(/^city-card-/)).toHaveLength(bundle.cities.length)

    for (const city of bundle.cities) {
      const card = screen.getByTestId(`city-card-${city.code}`)
      const rows = within(card).getAllByTestId(/^airport-row-/)
      expect(rows).toHaveLength(6)
      // One row for EVERY home airport, in canonical order.
      expect(rows.map((r) => r.getAttribute('data-origin'))).toEqual(ORIGINS)

      for (const route of city.routes) {
        const row = within(card).getByTestId(`airport-row-${route.origin}`)
        const fare = route.fare
        // Book on Google Flights: present (new tab, noopener) exactly when there is a fare.
        const book = within(row).queryByRole('link', { name: /book on google flights/i })
        expect(book?.getAttribute('href') ?? null).toBe(fare?.google_flights_link ?? null)
        expect(book?.getAttribute('target') ?? null).toBe(fare ? '_blank' : null)
        expect(book?.getAttribute('rel') ?? null).toBe(fare ? 'noopener noreferrer' : null)
        // Deal status: "-27% vs $740 median" / "Warming up 3/7d" / no fare.
        const warmup = `Warming up ${Math.min(route.sample_days, route.required_days)}/${route.required_days}d`
        expect(within(row).queryAllByText(warmup)).toHaveLength(route.status === 'WARMING_UP' ? 1 : 0)
        expect(within(row).queryAllByText(/vs\s+median/)).toHaveLength(route.status === 'VERIFIED' && route.baseline ? 1 : 0)
        expect(within(row).queryAllByText('No current fare', { exact: false })).toHaveLength(fare ? 0 : 1)
        expect(within(row).queryAllByText('flex')).toHaveLength(fare?.window === 'flex' ? 1 : 0)
      }
      // The best route is badged (Best, or Lowest when nothing is verified yet), and only it.
      const badged = rows.filter((r) => within(r).queryByText(/^(Best|Lowest)$/)).map((r) => r.getAttribute('data-origin'))
      expect(badged).toEqual(city.routes.filter((r) => r.is_best && r.fare).map((r) => r.origin))
    }

    expect(within(root).queryAllByText('No airport.')).toHaveLength(bundle.nation.is_gateway && bundle.nation.gateway_note ? 1 : 0)
    expect(within(root).queryAllByText('Restricted.')).toHaveLength(bundle.nation.restricted ? 1 : 0)
    expect(errorSpy).not.toHaveBeenCalled()
  })
})

describe('drill-down specifics', () => {
  it('shows the gateway note for each airport-less microstate', () => {
    for (const iso of ['MC', 'AD', 'LI', 'SM']) {
      const bundle = loadNation(`${iso}.json`)
      expect(bundle.nation.is_gateway).toBe(true)
      const { unmount } = render(
        <NationDetail bundle={bundle} originNames={originNames} requiredDays={7} focusedCity={null} onToggleCity={() => {}} />,
      )
      expect(screen.getByText('No airport.')).toBeInTheDocument()
      unmount()
    }
  })

  it('toggles the globe highlight for a city', async () => {
    const user = userEvent.setup()
    const bundle = loadNation('JP.json')
    const onToggle = vi.fn<(code: string) => void>()
    render(<NationDetail bundle={bundle} originNames={originNames} requiredDays={7} focusedCity={bundle.cities[0].code} onToggleCity={onToggle} />)
    const first = screen.getByTestId(`city-card-${bundle.cities[0].code}`)
    const toggle = within(first).getByRole('button', { name: /on globe/i })
    expect(toggle).toHaveAttribute('aria-pressed', 'true')
    await user.click(toggle)
    expect(onToggle).toHaveBeenCalledWith(bundle.cities[0].code)
  })
})
