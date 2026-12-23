import { render, screen, within } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import type { SummaryBundle, SummarySettings, TripType } from '../../types/bundles'
import { formatCalendarDay, plural } from '../../lib/format'
import { loadSummary } from '../../test/fixtures'
import { LooksFor } from './LooksFor'

const summary = loadSummary()
const { calendar, origins, settings } = summary
const points = summary.globe.points
const reach = (trip: TripType) => points.filter((p) => p.eligible.includes(trip)).length

function renderPage(change: (s: SummaryBundle) => SummaryBundle = (s) => s) {
  return render(<LooksFor summary={change(summary)} />)
}
const renderWith = (changed: Partial<SummarySettings>) => renderPage((s) => ({ ...s, settings: { ...s.settings, ...changed } }))

/** The section under the heading `name`. */
const section = (name: string) => within(screen.getByRole('region', { name }))
const items = (list: HTMLElement) => within(list).getAllByRole('listitem').map((li) => li.textContent)
const windowLine = (w: { name: string; first_day: string; last_day: string }) =>
  `${w.name}: ${formatCalendarDay(w.first_day)} to ${formatCalendarDay(w.last_day)}`

describe('What SkyWatch looks for', () => {
  it('says where the prices come from and lists the six home airports in order', () => {
    renderPage()
    expect(screen.getByRole('heading', { level: 2, name: 'What SkyWatch looks for' })).toBeInTheDocument()
    expect(
      section('Where the prices come from').getByText(
        "SkyWatch asks Kiwi.com for live fares. For each trip it searches round trips from all six home airports to the city's airports, so each price is the cheapest of your six home airports, and the trip says which one. Prices are for one adult in economy with the bags shown, and they can change until you book.",
      ),
    ).toBeInTheDocument()
    expect(
      section('Where the prices come from').getByText(
        'Kiwi.com does not sell every airline. In December 2026 it had no flights of United, Delta or Southwest, so compare with Google Flights before you book. The airline shown is the one on the ticket; a partner may fly the plane.',
      ),
    ).toBeInTheDocument()
    const airports = section('Home airports').getAllByRole('listitem').map((li) => li.textContent)
    expect(airports).toEqual(origins.map((o) => `${o.short_name} (${o.iata})`))
    expect(airports).toHaveLength(settings.origins.length)
  })

  it('names the home areas under the airports, or lets a trip start and end anywhere in a single one', () => {
    const { unmount } = renderPage()
    const areas = section('Home airports').getByText('A trip starts and ends in the same home area: EWR or JFK · PHL · IAD, BWI or DCA.')
    expect(areas.previousElementSibling).toBe(section('Home airports').getByRole('list'))
    unmount()

    renderWith({ home_areas: [settings.origins] })
    expect(section('Home airports').getByText('A trip can start and end at any of them.')).toBeInTheDocument()
    expect(screen.queryByText(/home area:/)).toBeNull()
  })

  it('describes each trip type with its days, its travel-time limit and the cities that can be close enough', () => {
    renderPage()
    const total = points.length
    expect(items(section('Trip types').getByRole('list'))).toEqual([
      [
        'Long weekend: leave on a Thursday, come back on Sunday (4 days).',
        'At most 6 h of travel each way (6 h 45 min on the way back), layovers included.',
        `${reach('long_weekend')} of ${total} cities can be close enough, judged by distance.`,
      ].join(''),
      [
        'Break, 8+ days: 8 to 10 days inside a break.',
        'At most 10 h of travel each way (10 h 45 min on the way back), layovers included.',
        `${reach('break_8')} of ${total} cities can be close enough, judged by distance.`,
      ].join(''),
      [
        'Break, 11+ days: 11 to 21 days inside a break.',
        'At most 24 h of travel each way, layovers included.',
        `${reach('break_11')} of ${total} cities can be close enough, judged by distance.`,
      ].join(''),
    ])
  })

  it('says below the trip types how the days count, when the first day starts and what a ticket covers', () => {
    renderPage()
    const list = section('Trip types').getByRole('list')
    const below: Array<string | null> = []
    for (let el = list.nextElementSibling; el !== null; el = el.nextElementSibling) below.push(el.textContent)
    expect(below).toEqual([
      'The days count from home to home: the first is the day you leave home, the last the day you are back home.',
      'On the first day of a long weekend or a break SkyWatch looks for flights that leave at 5:00 AM or later. When you have class on that day, flights from these airports count only after your last class: from 5:00 PM at IAD, 5:00 PM at BWI and 4:00 PM at DCA. For the other airports nothing changes. To change these hours, edit first_day_from_hour and class_day_from_hour in config/settings.yaml.',
      'Every connection is on one ticket, except where a trip says "Self-transfer possible". The flight out and the flight home can be two tickets of different airlines. Tickets on which you would have to skip the last flight are left out.',
    ])
  })

  const firstDay = () => section('Trip types').getByText(/^On the first day/).textContent

  it('follows the hours of the settings, and with 0 looks for flights at any hour of the first day', () => {
    const later = renderPage((s) => ({
      ...s,
      settings: { ...s.settings, first_day_from_hour: 7 },
      origins: s.origins.filter((o) => o.metro === 'NYC').map((o) => ({ ...o, class_day_from_hour: 18 })),
    }))
    expect(firstDay()).toContain('that leave at 7:00 AM or later. When')
    expect(firstDay()).toContain('after your last class: from 6:00 PM at EWR and 6:00 PM at JFK. To change these hours') // no other airport
    later.unmount()

    const anyHour = renderWith({ first_day_from_hour: 0 })
    expect(firstDay()).toContain('SkyWatch looks for flights at any hour. When')
    anyHour.unmount()

    renderPage((s) => ({
      ...s,
      settings: { ...s.settings, first_day_from_hour: 0 },
      calendar: { ...s.calendar, terms: [] },
    }))
    expect(firstDay()).toContain('SkyWatch looks for flights at any hour. To change this, edit first_day_from_hour in')
  })

  it('names the hours after class only as long as a term is not over and an airport has one', () => {
    const usual =
      'On the first day of a long weekend or a break SkyWatch looks for flights that leave at 5:00 AM or later. To change this, edit first_day_from_hour in config/settings.yaml.'
    const on = (today: string) => renderPage((s) => ({ ...s, calendar: { ...s.calendar, today } }))
    const lastDay = on('2027-04-28')
    expect(firstDay()).toContain('When you have class on that day')
    lastDay.unmount()

    const { unmount } = on('2027-04-29')
    expect(firstDay()).toBe(usual)
    unmount()

    const noTerm = renderPage((s) => ({ ...s, calendar: { ...s.calendar, terms: [] } }))
    expect(firstDay()).toBe(usual)
    noTerm.unmount()

    renderPage((s) => ({ ...s, origins: s.origins.map((o) => ({ ...o, class_day_from_hour: null })) }))
    expect(firstDay()).toBe(usual)
  })

  it('shows the data of the version before, which knows neither terms nor hours after class', () => {
    renderPage((s) => {
      const { terms: _terms, ...older } = s.calendar
      const airports = s.origins.map(({ class_day_from_hour: _hour, ...origin }) => origin)
      return { ...s, calendar: older, origins: airports } as unknown as SummaryBundle
    })
    expect(firstDay()).toContain('looks for flights that leave at 5:00 AM or later. To change this, edit')
    expect(screen.queryByText(/^You have class/)).toBeNull()
    expect(screen.getByText('No trip may touch these days:')).toBeInTheDocument()
  })

  it('lists the breaks, the terms and the blackouts with their years, and the calendar note under the breaks', () => {
    renderPage()
    const page = section(`Your calendar: ${calendar.name}`)
    const breaks = page.getByText(`${windowLine(calendar.breaks[0])} (${plural(calendar.breaks[0].days, 'day')})`).closest('ul')
    if (!breaks) throw new Error('the breaks are not a list')
    expect(items(breaks)).toEqual(calendar.breaks.map((b) => `${windowLine(b)} (${plural(b.days, 'day')})`))
    expect(items(breaks)).toContain('Spring break: Thu Mar 4, 2027 to Sun Mar 14, 2027 (11 days)')

    if (calendar.note === null) throw new Error('the sample data has no calendar note')
    const note = page.getByText(calendar.note)
    expect(note.previousElementSibling).toBe(breaks)

    const classes = page.getByText('You have class in these weeks, except after the first day of a break:')
    expect(classes.previousElementSibling).toBe(note)
    expect(items(classes.nextElementSibling as HTMLElement)).toEqual(['Spring classes: Mon Jan 11, 2027 to Wed Apr 28, 2027'])

    const intro = page.getByText('No trip may touch these days:')
    const blackouts = intro.nextElementSibling as HTMLElement
    expect(items(blackouts)).toEqual(calendar.blackouts.map(windowLine))
    expect(items(blackouts)).toContain('Fall finals: Fri Dec 11, 2026 to Thu Dec 17, 2026')
  })

  it('shows no note paragraph when the calendar has no note', () => {
    renderPage((s) => ({ ...s, calendar: { ...s.calendar, note: null } }))
    const page = section(`Your calendar: ${calendar.name}`)
    expect(page.queryByText(/Winter break/)).toBeNull()
    expect(page.getByText(/^You have class in these weeks/).previousElementSibling?.tagName).toBe('UL') // the breaks
  })

  it('leaves the terms out when there are none', () => {
    renderPage((s) => ({ ...s, calendar: { ...s.calendar, terms: [] } }))
    expect(screen.queryByText(/^You have class/)).toBeNull()
  })

  it('marks terms, breaks and blackouts that are over, and says when no break is configured', () => {
    const lastDay = renderPage((s) => ({ ...s, calendar: { ...s.calendar, today: '2027-03-14' } }))
    expect(screen.getByText('Spring break: Thu Mar 4, 2027 to Sun Mar 14, 2027 (11 days)')).toBeInTheDocument()
    expect(screen.getByText('Fall finals: Fri Dec 11, 2026 to Thu Dec 17, 2026 (over)')).toBeInTheDocument()
    expect(screen.queryAllByText(/\(over\)$/)).toHaveLength(1)
    lastDay.unmount()

    const { unmount } = renderPage((s) => ({ ...s, calendar: { ...s.calendar, today: '2027-03-15' } }))
    expect(screen.getByText('Spring break: Thu Mar 4, 2027 to Sun Mar 14, 2027 (11 days) (over)')).toBeInTheDocument()
    expect(screen.queryAllByText(/\(over\)$/)).toHaveLength(2)
    expect(screen.getByText('Spring classes: Mon Jan 11, 2027 to Wed Apr 28, 2027')).toBeInTheDocument()
    unmount()

    const afterClasses = renderPage((s) => ({ ...s, calendar: { ...s.calendar, today: '2027-04-29' } }))
    expect(screen.getByText('Spring classes: Mon Jan 11, 2027 to Wed Apr 28, 2027 (over)')).toBeInTheDocument()
    afterClasses.unmount()

    renderPage((s) => ({ ...s, calendar: { ...s.calendar, breaks: [], today: '2026-12-17' } }))
    expect(screen.getByText('Fall finals: Fri Dec 11, 2026 to Thu Dec 17, 2026')).toBeInTheDocument()
    expect(section(`Your calendar: ${calendar.name}`).getByText('No break is configured.')).toBeInTheDocument()
  })

  it('states the first and the last day of the trips and one line per active slot', () => {
    renderPage()
    const now = section('Trips SkyWatch looks for now')
    expect(
      now.getByText(
        'On Tue Dec 8 SkyWatch looks at trips that leave from Wed Dec 9, 2026 on and are back home by Wed Dec 8, 2027.',
      ),
    ).toBeInTheDocument()
    expect(items(now.getByRole('list'))).toEqual(
      calendar.slots.map(
        (s) =>
          `${s.label}: ${plural(s.options, 'date option')}, leaving from ${formatCalendarDay(s.first_depart)}, back by ${formatCalendarDay(s.last_return)}, for ${plural(reach(s.trip), 'city', 'cities')}.`,
      ),
    )
    expect(now.queryByText('No trip is open right now.')).toBeNull()
  })

  it('says "No trip is open right now." without an active slot', () => {
    renderPage((s) => ({ ...s, calendar: { ...s.calendar, slots: [] } }))
    const now = section('Trips SkyWatch looks for now')
    expect(now.getByText('No trip is open right now.')).toBeInTheDocument()
    expect(now.queryByRole('list')).toBeNull()
  })

  it('explains deal scores with the numbers of the settings', () => {
    const { unmount } = renderPage()
    expect(
      section('How deal scores work').getByText(
        'A trip gets a deal score once SkyWatch has its price from 3 earlier days. Until then it has a preview score, which compares its price per kilometre with similar trips. The deal score compares the current price with the usual price, the median of the lowest prices of the earlier days: 40% below usual or more scores 100, the usual price scores 50, and 40% above usual or more scores 0. When the cheapest date is over or sold out, the price jumps to the next date and counts as above usual until the usual price has followed. Alerts are sent for deal scores only, when a price seen in the newest scrape is at least 20% below usual.',
      ),
    ).toBeInTheDocument()
    unmount()

    renderWith({ min_baseline_days: 1, clamp_pct: 30, alert_min_drop_pct: 25 })
    const text = section('How deal scores work').getByText(/^A trip gets a deal score/).textContent
    expect(text).toContain('has its price from 1 earlier day.')
    expect(text).toContain('30% below usual or more scores 100')
    expect(text).toContain('30% above usual or more scores 0')
    expect(text).toContain('at least 25% below usual.')
  })

  it('shows a switched-off trip type without its limit and reach', () => {
    renderPage((s) => ({
      ...s,
      calendar: { ...s.calendar, trip_types: s.calendar.trip_types.map((t) => (t.trip === 'break_11' ? { ...t, enabled: false } : t)) },
    }))
    const types = section('Trip types')
    expect(types.getByText('Break, 11+ days: switched off.')).toBeInTheDocument()
    expect(types.queryByText(/^At most 24 h/)).toBeNull()
    expect(types.getAllByText(/ can be close enough, judged by distance\.$/)).toHaveLength(2)
  })

  it('counts a single watched city in the singular', () => {
    const near = points.filter((p) => p.eligible.includes('long_weekend')).slice(0, 1)
    renderPage((s) => ({ ...s, globe: { ...s.globe, points: near } }))
    expect(section('Trip types').getAllByText('1 of 1 city can be close enough, judged by distance.')).toHaveLength(calendar.trip_types.length)
  })

  it('writes the number of home airports as a word', () => {
    renderWith({ origins: ['EWR', 'JFK'], home_areas: [['EWR', 'JFK']] })
    const text = section('Where the prices come from').getByText(/^SkyWatch asks/).textContent
    expect(text).toContain("from all two home airports to the city's airports")
    expect(text).toContain('so each price is the cheapest of your two home airports, and')
  })

  it('links to the Telemetry & Health view', () => {
    renderPage()
    const link = screen.getByRole('link', { name: 'Telemetry & Health' })
    expect(link).toHaveAttribute('href', '#telemetry')
    expect(link.parentElement).toHaveTextContent('How often prices are checked: see Telemetry & Health.')
  })
})
