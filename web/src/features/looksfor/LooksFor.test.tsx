import { render, screen, within } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import type { SummaryBundle, SummarySettings, TripType } from '../../types/bundles'
import { formatCalendarDay } from '../../lib/format'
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
const renderCalendar = (changed: Partial<SummaryBundle['calendar']>) => renderPage((s) => ({ ...s, calendar: { ...s.calendar, ...changed } }))

/** The section under the heading `name`. */
const section = (name: string) => within(screen.getByRole('region', { name }))
/** The rows of the table of a section as the texts of their cells, the header first. */
const rows = (name: string) =>
  section(name)
    .getAllByRole('row')
    .map((row) => [...row.children].map((cell) => cell.textContent))
const rule = (name: string) => {
  const heading = section('Trip types').getByRole('heading', { level: 4, name })
  return heading.closest('li') as HTMLElement
}

describe('What SkyWatch looks for', () => {
  it('starts with the days it looks at now', () => {
    renderPage()
    expect(screen.getByRole('heading', { level: 2, name: 'What SkyWatch looks for' })).toBeInTheDocument()
    expect(
      screen.getByText(
        'On Tue Dec 8, 2026 it looks at trips that leave from Dec 9, 2026 on and are back home by Dec 8, 2027, on the days your calendar leaves free.',
      ),
    ).toBeInTheDocument()
  })

  it('has every part under its heading', () => {
    renderPage()
    expect(screen.getAllByRole('heading', { level: 3 }).map((h) => h.textContent)).toEqual([
      'Your calendar',
      'Trip types',
      'Trips SkyWatch looks for now',
      'Earliest takeoffs on the first day',
      'Where the prices come from',
      'Home airports and tickets',
      'How deal scores work',
    ])
  })

  describe('the calendar', () => {
    it('draws the year and gives the same days as a table', () => {
      renderPage()
      expect(section('Your calendar').getByText(calendar.name)).toBeInTheDocument()
      expect(screen.getByTestId('year')).toHaveAttribute('aria-hidden', 'true')
      expect(rows('Your calendar')).toEqual([
        ['Days', 'From', 'To'],
        ['Spring breakBreak, 11 days', 'Mar 4, 2027', 'Mar 14, 2027'],
        ['After graduationBreak, 61 days', 'May 17, 2027', 'Jul 16, 2027'],
        ['Spring classesClasses', 'Jan 11, 2027', 'Apr 28, 2027'],
        ['Fall finalsNo trips', 'Dec 11, 2026', 'Dec 17, 2026'],
        ['Spring finalsNo trips', 'May 1, 2027', 'May 7, 2027'],
        ['Commencement weekendNo trips', 'May 13, 2027', 'May 16, 2027'],
      ])
      expect(section('Your calendar').getByRole('cell', { name: 'Mar 4, 2027' })).toHaveAttribute('title', 'Thu Mar 4, 2027')
    })

    it('says how the days count and what the rows mean, and ends with the note of the calendar', () => {
      const { unmount } = renderPage()
      const counts = 'Days count from home to home: the first is the day you leave, the last the day you are back.'
      const text = section('Your calendar').getByText(/^Days count/).textContent
      expect(text).toBe(`${counts} You have no class after the first day of a break. No trip touches the days marked “No trips”. ${calendar.note}`)
      unmount()
      renderCalendar({ terms: [], blackouts: [], note: null })
      expect(section('Your calendar').getByText(/^Days count/).textContent).toBe(counts)
    })

    it('names what is over in one line, from the day after its last day', () => {
      const lastDay = renderCalendar({ today: '2027-03-14' })
      expect(section('Your calendar').getByText(/^Already over: /).textContent).toBe('Already over: Fall finals, Dec 11 to 17, 2026.')
      expect(rows('Your calendar').map(([name]) => name)).not.toContain('Fall finalsNo trips')
      expect(rows('Your calendar').map(([name]) => name)).toContain('Spring breakBreak, 11 days')
      lastDay.unmount()
      const dayAfter = renderCalendar({ today: '2027-04-29' })
      expect(section('Your calendar').getByText(/^Already over: /).textContent).toBe(
        'Already over: Spring break, Mar 4 to 14, 2027; Spring classes, Jan 11 to Apr 28, 2027; Fall finals, Dec 11 to 17, 2026.',
      )
      dayAfter.unmount()
      renderPage()
      expect(screen.queryByText(/^Already over/)).toBeNull()
    })

    it('says when no break is configured', () => {
      const { unmount } = renderPage()
      expect(screen.queryByText('No break is configured.')).toBeNull()
      unmount()
      renderCalendar({ breaks: [] })
      expect(section('Your calendar').getByText('No break is configured.')).toBeInTheDocument()
    })
  })

  describe('the trip types', () => {
    it('gives each its days, its travel-time limit and the cities that can be close enough', () => {
      renderPage()
      const total = points.length
      expect(section('Trip types').getAllByRole('listitem').map((li) => [...li.children].map((el) => el.textContent))).toEqual([
        [
          'Long weekendup to 6 h',
          'Leave on a Thursday, come back on Sunday: 4 days.',
          'At most 6 h of travel each way (6 h 45 min on the way back), layovers included.',
          `${reach('long_weekend')} of ${total} cities can be close enough, judged by distance.`,
        ],
        [
          'Break, 8+ daysup to 10 h',
          '8 to 10 days inside a break.',
          'At most 10 h of travel each way (10 h 45 min on the way back), layovers included.',
          `${reach('break_8')} of ${total} cities can be close enough, judged by distance.`,
        ],
        [
          'Break, 11+ daysup to 24 h',
          '11 to 21 days inside a break.',
          'At most 24 h of travel each way, layovers included.',
          `${reach('break_11')} of ${total} cities can be close enough, judged by distance.`,
        ],
      ])
    })

    it('shows a switched-off type without its limit and reach, and a type without a limit without one', () => {
      renderCalendar({
        trip_types: calendar.trip_types.map((t) =>
          t.trip === 'break_11' ? { ...t, enabled: false } : t.trip === 'break_8' ? { ...t, max_travel_minutes: null, return_max_travel_minutes: null } : t,
        ),
      })
      expect(rule('Break, 11+ days').textContent).toBe('Break, 11+ daysSwitched off.')
      expect(rule('Break, 8+ days')).toHaveTextContent('No travel-time limit.')
      expect(rule('Break, 8+ days')).not.toHaveTextContent('up to')
    })

    it('counts a single watched city in the singular', () => {
      const near = points.filter((p) => p.eligible.includes('long_weekend')).slice(0, 1)
      renderPage((s) => ({ ...s, globe: { ...s.globe, points: near } }))
      expect(section('Trip types').getAllByText('1 of 1 city can be close enough, judged by distance.')).toHaveLength(calendar.trip_types.length)
    })
  })

  describe('the trips it looks for now', () => {
    it('has one row per open trip', () => {
      renderPage()
      const short = (day: string) => formatCalendarDay(day, false)
      expect(rows('Trips SkyWatch looks for now')).toEqual([
        ['Trip', 'Date options', 'Leave from', 'Back by', 'Cities'],
        ...calendar.slots.map((s) => [
          `${s.label}${short(s.first_depart)} to ${short(s.last_return)}`,
          String(s.options),
          formatCalendarDay(s.first_depart),
          formatCalendarDay(s.last_return),
          String(reach(s.trip)),
        ]),
      ])
    })

    it('says "No trip is open right now." without one', () => {
      renderCalendar({ slots: [] })
      expect(section('Trips SkyWatch looks for now').getByText('No trip is open right now.')).toBeInTheDocument()
      expect(section('Trips SkyWatch looks for now').queryByRole('table')).toBeNull()
    })
  })

  describe('the earliest takeoffs', () => {
    const takeoffs = 'Earliest takeoffs on the first day'
    const classHours: Record<string, string> = { IAD: '5:00 PM', BWI: '5:00 PM', DCA: '4:00 PM' }
    const below = () => section(takeoffs).getByRole('table').nextElementSibling?.textContent
    const usual = 'To change this hour, edit first_day_from_hour in config/settings.yaml.'

    it('gives the hour of each home airport on most days and on days with class', () => {
      renderPage()
      expect(rows(takeoffs)).toEqual([
        ['Home airport', 'Most days', 'Class days'],
        ...origins.map((o) => [`${o.iata} ${o.short_name}`, '5:00 AM', classHours[o.iata] ?? '5:00 AM']),
      ])
      expect(below()).toBe(
        'When you have class on the first day, flights from IAD, BWI and DCA count only after your last class. To change these hours, edit first_day_from_hour and class_day_from_hour in config/settings.yaml.',
      )
    })

    it('follows the hours of the settings, and says "any hour" for 0', () => {
      const later = renderPage((s) => ({
        ...s,
        settings: { ...s.settings, first_day_from_hour: 7 },
        origins: s.origins.filter((o) => o.metro === 'NYC').map((o) => ({ ...o, class_day_from_hour: 18 })),
      }))
      expect(rows(takeoffs).slice(1)).toEqual([['EWR Newark', '7:00 AM', '6:00 PM'], ['JFK New York JFK', '7:00 AM', '6:00 PM']])
      expect(below()).toContain('flights from EWR and JFK count only after your last class')
      later.unmount()
      renderWith({ first_day_from_hour: 0 })
      expect(rows(takeoffs)[1]).toEqual(['EWR Newark', 'any hour', 'any hour'])
    })

    it('names the hours after class only as long as a term is not over and an airport has one', () => {
      const lastDay = renderCalendar({ today: '2027-04-28' })
      expect(rows(takeoffs)[0]).toContain('Class days')
      lastDay.unmount()
      const plain: Array<(s: SummaryBundle) => SummaryBundle> = [
        (s) => ({ ...s, calendar: { ...s.calendar, today: '2027-04-29' } }),
        (s) => ({ ...s, calendar: { ...s.calendar, terms: [] } }),
        (s) => ({ ...s, origins: s.origins.map((o) => ({ ...o, class_day_from_hour: null })) }),
      ]
      for (const change of plain) {
        const { unmount } = renderPage(change)
        expect(rows(takeoffs)[0]).toEqual(['Home airport', 'Every day'])
        expect(below()).toBe(usual)
        unmount()
      }
    })

    it('shows the data of the version before, which knows neither terms nor hours after class', () => {
      renderPage((s) => {
        const { terms: _terms, ...older } = s.calendar
        const airports = s.origins.map(({ class_day_from_hour: _hour, ...origin }) => origin)
        return { ...s, calendar: older, origins: airports } as unknown as SummaryBundle
      })
      expect(rows(takeoffs)[1]).toEqual(['EWR Newark', '5:00 AM'])
      expect(below()).toBe(usual)
      expect(rows('Your calendar').map(([name]) => name)).not.toContain('Spring classesClasses')
    })
  })

  it('says where the prices come from', () => {
    const { unmount } = renderPage()
    const source = section('Where the prices come from')
    expect(
      source.getByText(
        "SkyWatch asks Kiwi.com for live fares. For each trip it searches round trips from all six home airports to the city's airports, so each price is the cheapest of your six home airports, and the trip says which one. Prices are for one adult in economy with the bags shown, and they can change until you book.",
      ),
    ).toBeInTheDocument()
    expect(
      source.getByText(
        'Kiwi.com does not sell every airline. In December 2026 it had no flights of United, Delta or Southwest, so compare with Google Flights before you book. The airline shown is the one on the ticket; a partner may fly the plane.',
      ),
    ).toBeInTheDocument()
    unmount()
    renderWith({ origins: ['EWR', 'JFK'], home_areas: [['EWR', 'JFK']] })
    const text = section('Where the prices come from').getByText(/^SkyWatch asks/).textContent
    expect(text).toContain('from all two home airports')
    expect(text).toContain('the cheapest of your two home airports, and')
  })

  it('names the home areas, or lets a trip start and end anywhere in a single one, and says what a ticket covers', () => {
    const { unmount } = renderPage()
    const tickets = section('Home airports and tickets')
    expect(
      tickets.getByText(
        'A trip starts and ends in the same home area: Newark or New York JFK; Philadelphia; Washington Dulles, Baltimore BWI or Washington National.',
      ),
    ).toBeInTheDocument()
    expect(
      tickets.getByText(
        'Every connection is on one ticket, except where a trip says “Self-transfer possible”. The flight out and the flight home can be two tickets of different airlines. Tickets on which you would have to skip the last flight are left out.',
      ),
    ).toBeInTheDocument()
    unmount()
    renderWith({ home_areas: [settings.origins] })
    expect(section('Home airports and tickets').getByText('A trip can start and end at any of your home airports.')).toBeInTheDocument()
    expect(screen.queryByText(/home area:/)).toBeNull()
  })

  it('explains deal scores with the numbers of the settings', () => {
    const { unmount } = renderPage()
    const scores = section('How deal scores work')
    expect(
      scores.getByText(
        'A trip gets a deal score once SkyWatch has its price from 3 earlier days. Until then it has a preview score, which compares its price per kilometre with similar trips.',
      ),
    ).toBeInTheDocument()
    expect(
      scores.getByText(
        'The deal score compares the current price with the usual price, the median of the lowest prices of the earlier days: 40% below usual or more scores 100, the usual price 50, and 40% above usual or more 0. When the cheapest date is over or sold out, the price jumps to the next date and counts as above usual until the usual price has followed.',
      ),
    ).toBeInTheDocument()
    expect(scores.getByText('Alerts are sent for deal scores only, when a price seen in the newest scrape is at least 20% below usual.')).toBeInTheDocument()
    unmount()

    renderWith({ min_baseline_days: 1, clamp_pct: 30, alert_min_drop_pct: 25 })
    const text = screen.getByRole('region', { name: 'How deal scores work' }).textContent
    expect(text).toContain('has its price from 1 earlier day.')
    expect(text).toContain('30% below usual or more scores 100')
    expect(text).toContain('30% above usual or more 0')
    expect(text).toContain('at least 25% below usual.')
  })

  it('links to the Health page', () => {
    renderPage()
    expect(screen.getByRole('link', { name: 'How often prices are checked' })).toHaveAttribute('href', '#telemetry')
  })
})
