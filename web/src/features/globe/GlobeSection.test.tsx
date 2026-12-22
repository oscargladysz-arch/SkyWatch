import { act, fireEvent, render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { GlobeArc, SummaryBundle } from '../../types/bundles'
import { loadSummary } from '../../test/fixtures'
import { formatAge, formatUsd } from '../../lib/format'
import { GlobeSection } from './GlobeSection'

const summary = loadSummary()
/** The fixed clock of the sample data; every age counts from it. */
const NOW = Date.parse(summary.generated_at)
const HOUR = 3_600_000
const activeTypes = summary.calendar.trip_types.filter((t) => summary.calendar.slots.some((s) => s.trip === t.trip))

function renderSection(bundle: SummaryBundle = summary) {
  return render(<GlobeSection summary={bundle} selectedNation={null} selectedCity={null} onSelectCity={() => {}} />)
}

const stored = (key: string): unknown => JSON.parse(window.localStorage.getItem(key) ?? 'null')
const caption = () => screen.getByText(/ drawn · /)
const withArcs = (keep: (a: GlobeArc) => boolean): SummaryBundle => ({
  ...summary,
  globe: { ...summary.globe, arcs: summary.globe.arcs.filter(keep) },
})
const setSlider = (value: number) => fireEvent.change(screen.getByRole('slider'), { target: { value: String(value) } })

// Only Date is faked, so timers and user-event run as usual.
beforeEach(() => {
  vi.useFakeTimers({ now: NOW, toFake: ['Date'] })
})
afterEach(() => {
  vi.useRealTimers()
})

/** The deals the list must show: the five VERIFIED arcs with the highest deal score, then lower price, then order. */
function expectedDeals(arcs: readonly GlobeArc[]): GlobeArc[] {
  const verified = arcs.filter((a) => a.status === 'VERIFIED')
  return verified
    .map((a, i) => ({ a, i }))
    .sort(
      (x, y) =>
        y.a.scores.deal_score! - x.a.scores.deal_score! ||
        y.a.scores.drop_pct! - x.a.scores.drop_pct! ||
        x.a.price_usd - y.a.price_usd ||
        x.i - y.i,
    )
    .slice(0, 5)
    .map((x) => x.a)
}

describe('GlobeSection without WebGL', () => {
  it('explains the fallback and lists the best deals of the best arcs', () => {
    renderSection()
    expect(screen.getByText('3D globe unavailable')).toBeInTheDocument()
    expect(
      screen.getByText(
        'This browser has WebGL turned off or unsupported, so the globe cannot render. Every nation and trip is still in the directory and on the nation pages.',
      ),
    ).toBeInTheDocument()
    const fallback = screen.getByTestId('deal-globe-fallback')
    expect(within(fallback).getByRole('heading', { name: 'Best deals' })).toBeInTheDocument()
    const deals = expectedDeals(summary.globe.arcs.filter((a) => a.is_city_best))
    expect(deals.length).toBe(5)
    const links = within(fallback).getAllByRole('link')
    expect(links.map((l) => l.getAttribute('href'))).toEqual(deals.map((a) => `#nation/${a.iso2}/${a.city}`))
    links.forEach((link, i) => {
      const a = deals[i]
      expect(link).toHaveTextContent(`${a.city_name}, ${a.nation}`)
      expect(link).toHaveTextContent(`${a.label} · checked ${formatAge(a.observed_at, NOW)}`)
      expect(link).toHaveTextContent(formatUsd(a.price_usd))
      expect(within(link).getByText(/ vs usual$/)).toBeInTheDocument()
    })
  })

  it('orders deals of one score by the larger drop, then by the lower price', () => {
    const best = summary.globe.arcs.filter((a) => a.is_city_best && a.status === 'VERIFIED').slice(0, 6)
    const arcs = best.map((a, i): GlobeArc => ({ ...a, price_usd: i < 2 ? 900 - i : 900 + i, scores: { ...a.scores, deal_score: 100, drop_pct: i < 2 ? 40 : 40 + i } }))
    renderSection({ ...summary, globe: { ...summary.globe, arcs } })
    const order = [5, 4, 3, 2, 1].map((i) => `#nation/${arcs[i].iso2}/${arcs[i].city}`)
    expect(screen.getAllByRole('link').map((l) => l.getAttribute('href'))).toEqual(order)
  })

  it('counts the ages of the best deals on while the page stays open', () => {
    vi.useFakeTimers({ now: NOW, toFake: ['Date', 'setInterval', 'clearInterval'] })
    const deal = summary.globe.arcs.find((a) => a.status === 'VERIFIED' && a.is_city_best && a.observed_at === summary.generated_at)!
    renderSection(withArcs((a) => a.key === deal.key))
    const link = within(screen.getByTestId('deal-globe-fallback')).getByRole('link')
    expect(link).toHaveTextContent(`${deal.label} · checked within the last hour`)
    act(() => {
      vi.advanceTimersByTime(HOUR)
    })
    expect(link).toHaveTextContent(`${deal.label} · checked 1 hour ago`)
    act(() => {
      vi.advanceTimersByTime(HOUR)
    })
    expect(link).toHaveTextContent(`${deal.label} · checked 2 hours ago`)
  })

  it('says how a trip gets a deal score when no trip has one', () => {
    renderSection(withArcs((a) => a.status !== 'VERIFIED'))
    const text = `No deal scores yet. A trip gets one once SkyWatch has its price from ${summary.settings.min_baseline_days} earlier days.`
    expect(screen.getByText(text)).toBeInTheDocument()
    // The slider is not the reason, so its button would not help.
    setSlider(40)
    expect(screen.getByText(text)).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Show all prices' })).toBeNull()
  })

  it('says that only the chosen trip type has no deal score yet', async () => {
    const user = userEvent.setup()
    renderSection(withArcs((a) => a.trip !== 'long_weekend' || a.status !== 'VERIFIED'))
    const list = within(screen.getByTestId('deal-globe-fallback'))
    expect(list.getAllByRole('link').length).toBeGreaterThan(0)
    await user.click(screen.getByRole('radio', { name: 'Long weekend' }))
    expect(
      list.getByText(
        `No trip of the type "Long weekend" has a deal score yet. A trip gets one once SkyWatch has its price from ${summary.settings.min_baseline_days} earlier days.`,
      ),
    ).toBeInTheDocument()
    expect(list.queryAllByRole('link')).toHaveLength(0)
  })

  it('says when the slider hides every deal, and shows all prices again with one click', async () => {
    const user = userEvent.setup()
    renderSection(withArcs((a) => (a.scores.drop_pct ?? 0) < 40))
    const list = within(screen.getByTestId('deal-globe-fallback'))
    const before = list.getAllByRole('link').map((l) => l.getAttribute('href'))
    setSlider(40)
    expect(list.getByText('No trip is at least 40% below its usual price.')).toBeInTheDocument()
    expect(list.queryAllByRole('link')).toHaveLength(0)

    await user.click(screen.getByRole('radio', { name: 'Long weekend' }))
    expect(list.getByText('No trip of the type "Long weekend" is at least 40% below its usual price.')).toBeInTheDocument()

    await user.click(screen.getByRole('radio', { name: 'All trips' }))
    await user.click(list.getByRole('button', { name: 'Show all prices' }))
    expect(screen.getByRole('slider')).toHaveAttribute('aria-valuetext', 'All prices')
    expect(list.getAllByRole('link').map((l) => l.getAttribute('href'))).toEqual(before)
  })
})

describe('GlobeSection controls', () => {
  it('offers all trips and each trip type with an active slot', () => {
    renderSection()
    const group = screen.getByRole('group', { name: 'Trip type' })
    expect(within(group).getAllByRole('radio').map((r) => r.closest('label')?.textContent)).toEqual([
      'All trips',
      ...activeTypes.map((t) => t.label),
    ])
    expect(within(group).getByRole('radio', { name: 'All trips' })).toBeChecked()
  })

  it('captions the best trip per city and stores the chosen trip type', async () => {
    const user = userEvent.setup()
    renderSection()
    const best = summary.globe.arcs.filter((a) => a.is_city_best).length
    expect(caption()).toHaveTextContent(`${best} trips drawn · best trip per city`)

    const type = activeTypes.find((t) => t.trip === 'long_weekend')!
    await user.click(screen.getByRole('radio', { name: type.label }))
    expect(stored('skywatch.globe.trip')).toBe('long_weekend')
    const cities = new Set(summary.globe.arcs.filter((a) => a.trip === 'long_weekend').map((a) => a.city))
    expect(caption()).toHaveTextContent(`${cities.size} ${cities.size === 1 ? 'trip' : 'trips'} drawn · ${type.label}`)
  })

  it('reads a stored trip type and treats any other stored value as all trips', () => {
    window.localStorage.setItem('skywatch.globe.trip', JSON.stringify('break_11'))
    const { unmount } = renderSection()
    expect(screen.getByRole('radio', { name: activeTypes.find((t) => t.trip === 'break_11')!.label })).toBeChecked()
    unmount()
    window.localStorage.setItem('skywatch.globe.trip', JSON.stringify('EWR'))
    renderSection()
    expect(screen.getByRole('radio', { name: 'All trips' })).toBeChecked()
  })

  it('shows all trips when the stored trip type has no active slot any more', () => {
    window.localStorage.setItem('skywatch.globe.trip', JSON.stringify('break_11'))
    renderSection({ ...summary, calendar: { ...summary.calendar, slots: summary.calendar.slots.filter((s) => s.trip === 'long_weekend') } })
    expect(screen.getByRole('radio', { name: 'All trips' })).toBeChecked()
    expect(caption()).toHaveTextContent('best trip per city')
  })

  it('switches the color mode, stores it and describes the colors of both modes', async () => {
    const user = userEvent.setup()
    renderSection()
    const clamp = summary.settings.clamp_pct
    expect(screen.getByRole('radio', { name: 'Deal score' })).toBeChecked()
    const legend = screen.getByRole('figure', { name: "Color: the price against the trip's usual price" })
    for (const text of [`${clamp}% below usual`, 'Usual', `${clamp}% above usual`, 'Warming up', 'No price']) {
      expect(within(legend).getByText(text)).toBeInTheDocument()
    }

    // Cheap is on the left: the ends, the bar and the ticks of the tiers (30, 15, 5, -5 and -20% below usual).
    expect(legend).toHaveTextContent(/40% below usual\s*Usual\s*40% above usual/)
    expect(legend.innerHTML).toMatch(/linear-gradient\(to right, (#00E676|rgb\(0, 230, 118\)) 0/i)
    const ticks = [...legend.querySelectorAll<HTMLElement>('[style*="left"]')].map((tick) => tick.style.left)
    expect(ticks).toEqual(['12.5%', '31.25%', '43.75%', '56.25%', '75%'])

    const preview = screen.getByRole('radio', { name: 'Preview score' })
    expect(preview.closest('label')).toHaveAttribute(
      'title',
      'Colors every trip with a price by its preview score, which compares its price per kilometre with similar trips.',
    )
    await user.click(preview)
    expect(stored('skywatch.globe.colorMode')).toBe('preview')
    expect(screen.getAllByRole('figure')).toEqual([legend])
    expect(legend).toHaveAccessibleName('Color: the preview score, the price per kilometre against similar trips')
    for (const text of ['Score 100', 'Score 50', 'Score 0', 'No price']) {
      expect(within(legend).getByText(text)).toBeInTheDocument()
    }
    expect(legend).toHaveTextContent(/Score 100\s*Score 50\s*Score 0/)
    expect(within(legend).queryByText('Warming up')).toBeNull()
  })

  it('keeps only deals at least as far below usual as the slider says', () => {
    // The slider is not stored: it starts at all prices whatever the browser holds, and writes nothing.
    window.localStorage.setItem('skywatch.globe.minDrop', '35')
    renderSection()
    const slider = screen.getByRole('slider')
    expect(slider).toHaveAttribute('aria-valuetext', 'All prices')
    setSlider(20)
    expect(slider).toHaveAttribute('aria-valuetext', 'Deals at least 20% below usual')
    expect(stored('skywatch.globe.minDrop')).toBe(35)
    const kept = summary.globe.arcs.filter((a) => a.is_city_best && a.status === 'VERIFIED' && a.scores.drop_pct! >= 20).length
    expect(caption()).toHaveTextContent(`${kept} ${kept === 1 ? 'trip' : 'trips'} drawn · best trip per city`)
  })
})
