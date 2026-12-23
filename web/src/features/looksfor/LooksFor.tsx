/**
 * "What SkyWatch looks for" (ARCHITECTURE.md §10.8): where the prices come from, the home airports, the trip
 * types, the owner's calendar, the trips open on the run day and how deal scores work. Every number comes from
 * summary.calendar, summary.origins, summary.settings and summary.globe.points.
 */
import type { ReactNode } from 'react'
import type { CalendarBlock, CalendarWindow, SummaryBundle, TripType } from '../../types/bundles'
import { formatCalendarDay, formatClock, formatDay, plural } from '../../lib/format'
import { cheapestOfText, homeAirportsText, limitText, listText, tripTypeText } from '../../lib/tripText'

interface LooksForProps {
  summary: SummaryBundle
}

/** 'EWR or JFK' and, with the British rule, no comma before the last 'or': 'IAD, BWI or DCA'. */
const orList = new Intl.ListFormat('en-GB', { type: 'disjunction' })

/** Where a trip starts and ends: "… in the same home area: EWR or JFK · PHL · IAD, BWI or DCA." */
function homeAreasText(areas: readonly (readonly string[])[]): string {
  if (areas.length === 1) return 'A trip can start and end at any of them.'
  return `A trip starts and ends in the same home area: ${areas.map((area) => orList.format(area)).join(' · ')}.`
}

/** The weeks with classes. A page can meet data of the version before, which has no terms and no class_day_from_hour. */
const termsOf = (calendar: Partial<Pick<CalendarBlock, 'terms'>>) => calendar.terms ?? []

/** 17 gives '5:00 PM'. Any day will do: formatClock shows the time alone. */
const hourText = (hour: number) => formatClock(`2027-01-01T${String(hour).padStart(2, '0')}:00`)

/** The local hours from which a trip takes off on its first day. 0 is any hour; an airport can have its own for class days. */
function firstDayText({ settings, origins, calendar }: SummaryBundle): string {
  const fromHour = settings.first_day_from_hour
  const usual = fromHour === 0 ? 'at any hour' : `that leave at ${hourText(fromHour)} or later`
  const text = `On the first day of a long weekend or a break SkyWatch looks for flights ${usual}.`
  const own = origins.flatMap((o) => (typeof o.class_day_from_hour === 'number' ? [`${hourText(o.class_day_from_hour)} at ${o.iata}`] : []))
  if (own.length === 0 || !termsOf(calendar).some((term) => term.last_day >= calendar.today)) {
    return `${text} To change this, edit first_day_from_hour in config/settings.yaml.`
  }
  return [
    text,
    `When you have class on that day, flights from these airports count only after your last class: from ${listText(own)}.`,
    ...(own.length < origins.length ? ['For the other airports nothing changes.'] : []),
    'To change these hours, edit first_day_from_hour and class_day_from_hour in config/settings.yaml.',
  ].join(' ')
}

/** "Fall finals: Fri Dec 11, 2026 to Thu Dec 17, 2026" */
function windowText(w: CalendarWindow): string {
  return `${w.name}: ${formatCalendarDay(w.first_day)} to ${formatCalendarDay(w.last_day)}`
}

/** Terms or blackouts under a line that says what they mean; nothing when there are none. */
function Windows({ intro, windows, today }: { intro: string; windows: CalendarWindow[]; today: string }) {
  if (windows.length === 0) return null
  return (
    <>
      <p>{intro}</p>
      <ul className="space-y-0.5">
        {windows.map((w) => (
          <li key={w.id}>
            {windowText(w)}
            {w.last_day < today ? ' (over)' : ''}
          </li>
        ))}
      </ul>
    </>
  )
}

function Section({ id, title, children }: { id: string; title: string; children: ReactNode }) {
  return (
    <section aria-labelledby={id} className="space-y-2">
      <h3 id={id} className="text-sm font-bold text-ink">
        {title}
      </h3>
      {children}
    </section>
  )
}

export function LooksFor({ summary }: LooksForProps) {
  const { calendar, origins, settings } = summary
  const { points } = summary.globe
  const reach = (trip: TripType) => points.filter((p) => p.eligible.includes(trip)).length
  const homeCount = settings.origins.length

  return (
    <article aria-labelledby="looks-for-title" className="mx-auto max-w-3xl space-y-6 px-4 py-6 text-xs leading-relaxed text-ink-2">
      <h2 id="looks-for-title" className="text-lg font-bold text-ink">
        What SkyWatch looks for
      </h2>

      <Section id="looks-for-source" title="Where the prices come from">
        <p>
          SkyWatch asks Kiwi.com for live fares. For each trip it searches round trips from all {homeAirportsText(homeCount)} to
          the city&apos;s airports, so each price is the {cheapestOfText(homeCount)}, and the trip says which one. Prices are for
          one adult in economy with the bags shown, and they can change until you book.
        </p>
        <p>
          Kiwi.com does not sell every airline. In December 2026 it had no flights of United, Delta or Southwest, so compare with
          Google Flights before you book. The airline shown is the one on the ticket; a partner may fly the plane.
        </p>
      </Section>

      <Section id="looks-for-origins" title="Home airports">
        <ul className="flex flex-wrap gap-x-4 gap-y-1">
          {origins.map((o) => (
            <li key={o.iata}>
              {o.short_name} ({o.iata})
            </li>
          ))}
        </ul>
        <p>{homeAreasText(settings.home_areas)}</p>
      </Section>

      <Section id="looks-for-trip-types" title="Trip types">
        <ul className="space-y-3">
          {calendar.trip_types.map((t) => (
            <li key={t.trip} className="space-y-0.5">
              <p className="text-ink">{tripTypeText(t)}</p>
              {t.enabled && (
                <>
                  <p>{limitText(t)}</p>
                  <p>
                    {reach(t.trip)} of {plural(points.length, 'city', 'cities')} can be close enough, judged by distance.
                  </p>
                </>
              )}
            </li>
          ))}
        </ul>
        <p>The days count from home to home: the first is the day you leave home, the last the day you are back home.</p>
        <p>{firstDayText(summary)}</p>
        <p>
          Every connection is on one ticket, except where a trip says &quot;Self-transfer possible&quot;. The flight out and the
          flight home can be two tickets of different airlines. Tickets on which you would have to skip the last flight are left
          out.
        </p>
      </Section>

      <Section id="looks-for-calendar" title={`Your calendar: ${calendar.name}`}>
        {calendar.breaks.length === 0 ? (
          <p>No break is configured.</p>
        ) : (
          <ul className="space-y-0.5">
            {calendar.breaks.map((b) => (
              <li key={b.id}>
                {windowText(b)} ({plural(b.days, 'day')}){b.last_day < calendar.today ? ' (over)' : ''}
              </li>
            ))}
          </ul>
        )}
        {calendar.note !== null && <p>{calendar.note}</p>}
        <Windows
          intro="You have class in these weeks, except after the first day of a break:"
          windows={termsOf(calendar)}
          today={calendar.today}
        />
        <Windows intro="No trip may touch these days:" windows={calendar.blackouts} today={calendar.today} />
      </Section>

      <Section id="looks-for-now" title="Trips SkyWatch looks for now">
        <p>
          On {formatDay(calendar.today)} SkyWatch looks at trips that leave from {formatCalendarDay(calendar.first_depart)} on and
          are back home by {formatCalendarDay(calendar.last_return)}.
        </p>
        {calendar.slots.length === 0 ? (
          <p>No trip is open right now.</p>
        ) : (
          <ul className="space-y-0.5">
            {calendar.slots.map((s) => (
              <li key={s.id}>
                {s.label}: {plural(s.options, 'date option')}, leaving from {formatCalendarDay(s.first_depart)}, back by{' '}
                {formatCalendarDay(s.last_return)}, for {plural(reach(s.trip), 'city', 'cities')}.
              </li>
            ))}
          </ul>
        )}
      </Section>

      <Section id="looks-for-scores" title="How deal scores work">
        <p>
          A trip gets a deal score once SkyWatch has its price from {plural(settings.min_baseline_days, 'earlier day')}. Until then it
          has a preview score, which compares its price per kilometre with similar trips. The deal score compares the current price
          with the usual price, the median of the lowest prices of the earlier days: {settings.clamp_pct}% below usual or more scores
          100, the usual price scores 50, and {settings.clamp_pct}% above usual or more scores 0. When the cheapest date is over or
          sold out, the price jumps to the next date and counts as above usual until the usual price has followed. Alerts are sent
          for deal scores only, when a price seen in the newest scrape is at least {settings.alert_min_drop_pct}% below usual.
        </p>
      </Section>

      <p>
        How often prices are checked: see{' '}
        <a href="#telemetry" className="text-ink underline decoration-line-strong underline-offset-2 hover:text-select">
          Telemetry &amp; Health
        </a>
        .
      </p>
    </article>
  )
}
