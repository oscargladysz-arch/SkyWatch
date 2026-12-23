/**
 * "What SkyWatch looks for" (ARCHITECTURE.md §10.8): the owner's calendar as a year, the trip types, the trips open on
 * the run day, the earliest takeoffs, where the prices come from and how deal scores work. Every number comes from
 * summary.calendar, summary.origins, summary.settings and summary.globe.points.
 */
import { type RefObject, useRef } from 'react'
import type { CalendarBlock, CalendarWindow, SummaryBundle, TripType, TripTypeInfo } from '../../types/bundles'
import { type Column, type Row, Section, Sheet, Table } from '../../components/sheet'
import { formatCalendarDay, formatClock, formatDates, formatMinutes, parseCalendarDate, plural } from '../../lib/format'
import { useElementSize } from '../../lib/hooks'
import { cx } from '../../lib/status'
import { cheapestOfText, homeAirportsText, limitText, listText, tripTypeText } from '../../lib/tripText'
import { type Year, type YearLabel, type YearRow, yearOf } from './year'

const WATER: Readonly<Record<TripType, string>> = { long_weekend: 'bg-near', break_8: 'bg-mid', break_11: 'bg-far' }

/** 'Newark or New York JFK' and, with the British rule, no comma before the last 'or'. */
const orList = new Intl.ListFormat('en-GB', { type: 'disjunction' })

/** The weeks with classes. A page can meet data of the version before, which has no terms and no class_day_from_hour. */
const termsOf = (calendar: Partial<Pick<CalendarBlock, 'terms'>>) => calendar.terms ?? []

/** 17 gives '5:00 PM'. Any day will do: formatClock shows the time alone. */
const hourText = (hour: number) => (hour === 0 ? 'any hour' : formatClock(`2027-01-01T${String(hour).padStart(2, '0')}:00`))

/** 'Mar 4, 2027' with the weekday in the title. */
const dayCell = (day: string) => ({ text: formatCalendarDay(day, false), title: formatCalendarDay(day) })

const BAR: Readonly<Record<YearRow['name'], string>> = { 'Long weekends': 'bg-near', Breaks: 'bg-mid', Classes: 'bg-rest', 'No trips': 'bg-ink' }

function labelStyle({ side, at }: YearLabel) {
  return side === 'before' ? { right: `${100 - at}%` } : { left: `${at}%` }
}

/** The year as rows of bars. The table below it says the same, so it is hidden from screen readers. */
function YearChart({ year: { months, rows }, axisRef }: { year: Year; axisRef: RefObject<HTMLDivElement | null> }) {
  return (
    <div data-testid="year" aria-hidden className="relative pt-6 text-xs lg:pl-37.5">
      <div ref={axisRef} className="absolute inset-y-0 right-0 left-0 lg:left-37.5">
        {months.map(({ name, at }, i) => (
          <span
            key={name + String(at)}
            className={cx('absolute inset-y-0 border-l border-line pl-1 text-ink-2', i % 2 === 1 && 'max-sm:text-transparent')}
            style={{ left: `${at}%` }}
          >
            {name}
          </span>
        ))}
      </div>
      {rows.map(({ name, bars, labels }) => (
        <div key={name} className="relative py-1 lg:py-2">
          <b className="relative block pb-0.5 lg:absolute lg:top-1/2 lg:-left-37.5 lg:-translate-y-1/2 lg:pb-0">{name}</b>
          <div className="relative h-5.5">
            {bars.map(({ id, start, width }) => (
              <span key={id} className={cx('absolute inset-y-0 min-w-0.5 rounded-xs lg:min-w-1', BAR[name])} style={{ left: `${start}%`, width: `calc(${width}% - 1px)` }} />
            ))}
            {labels.map((label) => (
              <span
                key={label.text}
                className={cx('absolute top-0.75 whitespace-nowrap', label.side === 'inside' && name !== 'Classes' && 'text-white')}
                style={labelStyle(label)}
              >
                {label.text}
              </span>
            ))}
          </div>
        </div>
      ))}
    </div>
  )
}

function Calendar({ calendar }: { calendar: CalendarBlock }) {
  const axisRef = useRef<HTMLDivElement>(null)
  const year = yearOf(calendar, useElementSize(axisRef).width)
  const windows = [
    ...calendar.breaks.map((w) => ({ w, kind: `Break, ${plural(w.days, 'day')}` })),
    ...termsOf(calendar).map((w) => ({ w, kind: 'Classes' })),
    ...calendar.blackouts.map((w) => ({ w, kind: 'No trips' })),
  ]
  const isOver = (w: CalendarWindow) => w.last_day < calendar.today
  const over = windows.filter(({ w }) => isOver(w)).map(({ w }) => `${w.name}, ${formatDates(w.first_day, w.last_day)}, ${parseCalendarDate(w.last_day)?.year}`)
  const rows: Row[] = windows
    .filter(({ w }) => !isOver(w))
    .map(({ w, kind }) => ({
      id: w.id,
      cells: [
        <>
          {w.name}
          <span className="block text-xs font-normal text-ink-2">{kind}</span>
        </>,
        dayCell(w.first_day),
        dayCell(w.last_day),
      ],
    }))
  const text = [
    'Days count from home to home: the first is the day you leave, the last the day you are back.',
    termsOf(calendar).length > 0 && 'You have no class after the first day of a break.',
    calendar.blackouts.length > 0 && 'No trip touches the days marked “No trips”.',
    calendar.note,
  ]
  return (
    <Section title="Your calendar">
      <p className="-mt-2 text-ink-2">{calendar.name}</p>
      <YearChart year={year} axisRef={axisRef} />
      {/* Where the labels of the bars have all these days, the table is for screen readers alone. */}
      <div className={cx(year.complete && 'sr-only')}>
        <Table caption="Days of your calendar" columns={[{ label: 'Days' }, { label: 'From' }, { label: 'To' }]} rows={rows} />
      </div>
      {calendar.breaks.length === 0 && <p>No break is configured.</p>}
      <p className="max-w-[80ch] text-ink-2">{text.filter(Boolean).join(' ')}</p>
      {over.length > 0 && <p className="text-ink-2">{`Already over: ${over.join('; ')}.`}</p>}
    </Section>
  )
}

function TripTypeRule({ type, reach, total }: { type: TripTypeInfo; reach: number; total: number }) {
  return (
    <li className="flex flex-col gap-2">
      <div className={cx('flex min-h-11 items-center justify-between gap-2 rounded-md px-3.5 whitespace-nowrap text-white', WATER[type.trip])}>
        <h4 className="font-bold">{type.label}</h4>
        {type.enabled && type.max_travel_minutes !== null && <span>up to {formatMinutes(type.max_travel_minutes)}</span>}
      </div>
      <p>{tripTypeText(type)}</p>
      {type.enabled && (
        <>
          <p>{limitText(type)}</p>
          <p className="text-ink-2">{`${reach} of ${plural(total, 'city', 'cities')} can be close enough, judged by distance.`}</p>
        </>
      )}
    </li>
  )
}

const SLOT_COLUMNS: readonly Column[] = [
  { label: 'Trip' },
  { label: 'Date options' },
  { label: 'Leave from', wide: true },
  { label: 'Back by', wide: true },
  { label: 'Cities' },
]

/** The home airports with the local hour from which a trip takes off on its first day; some have their own for class days. */
function Takeoffs({ summary: { origins, settings, calendar } }: { summary: SummaryBundle }) {
  const usual = hourText(settings.first_day_from_hour)
  const own = origins.filter((o) => typeof o.class_day_from_hour === 'number')
  const classes = own.length > 0 && termsOf(calendar).some((term) => term.last_day >= calendar.today)
  const rows = origins.map((o) => ({
    id: o.iata,
    cells: [
      <>
        {o.iata} <span className="font-normal text-ink-2">{o.short_name}</span>
      </>,
      usual,
      ...(classes ? [typeof o.class_day_from_hour === 'number' ? hourText(o.class_day_from_hour) : usual] : []),
    ],
  }))
  const columns = classes ? [{ label: 'Home airport' }, { label: 'Most days' }, { label: 'Class days' }] : [{ label: 'Home airport' }, { label: 'Every day' }]
  return (
    <Section title="Earliest takeoffs on the first day">
      <Table caption="Earliest takeoffs on the first day" columns={columns} rows={rows} />
      <p className="text-ink-2">
        {classes
          ? `When you have class on the first day, flights from ${listText(own.map((o) => o.iata))} count only after your last class. To change these hours, edit first_day_from_hour and class_day_from_hour in config/settings.yaml.`
          : 'To change this hour, edit first_day_from_hour in config/settings.yaml.'}
      </p>
    </Section>
  )
}

export function LooksFor({ summary }: { summary: SummaryBundle }) {
  const { calendar, origins, settings } = summary
  const { points } = summary.globe
  const reach = (trip: TripType) => points.filter((p) => p.eligible.includes(trip)).length
  const homeCount = settings.origins.length
  const airportName = (iata: string) => origins.find((o) => o.iata === iata)?.short_name ?? iata
  const areas = settings.home_areas.map((area) => orList.format(area.map(airportName)))
  const short = (day: string) => formatCalendarDay(day, false)

  return (
    <article aria-labelledby="looks-for-title">
      <Sheet>
        <header className="flex flex-col gap-2">
          <h2 id="looks-for-title" className="text-2xl font-bold md:text-4xl">
            What SkyWatch looks for
          </h2>
          <p className="max-w-[80ch] text-ink-2">
            {`On ${formatCalendarDay(calendar.today)} it looks at trips that leave from ${short(calendar.first_depart)} on and are back home by ${short(calendar.last_return)}, on the days your calendar leaves free.`}
          </p>
        </header>

        <Calendar calendar={calendar} />

        <Section title="Trip types">
          <ul className="grid gap-6 md:grid-cols-3">
            {calendar.trip_types.map((t) => (
              <TripTypeRule key={t.trip} type={t} reach={reach(t.trip)} total={points.length} />
            ))}
          </ul>
        </Section>

        <div className="grid gap-x-16 gap-y-8 lg:grid-cols-[minmax(0,8fr)_minmax(0,7fr)]">
          <Section title="Trips SkyWatch looks for now">
            {calendar.slots.length === 0 ? (
              <p>No trip is open right now.</p>
            ) : (
              <Table
                caption="Trips SkyWatch looks for now"
                columns={SLOT_COLUMNS}
                rows={calendar.slots.map((s) => ({
                  id: s.id,
                  cells: [
                    <>
                      {s.label}
                      <span className="block text-xs font-normal text-ink-2 sm:hidden">{`${short(s.first_depart)} to ${short(s.last_return)}`}</span>
                    </>,
                    s.options,
                    formatCalendarDay(s.first_depart),
                    formatCalendarDay(s.last_return),
                    reach(s.trip),
                  ],
                }))}
              />
            )}
          </Section>
          <Takeoffs summary={summary} />
        </div>

        <div className="grid gap-x-12 gap-y-8 lg:grid-cols-3">
          <Section title="Where the prices come from">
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
          <Section title="Home airports and tickets">
            <p>
              {areas.length === 1
                ? 'A trip can start and end at any of your home airports.'
                : `A trip starts and ends in the same home area: ${areas.join('; ')}.`}
            </p>
            <p>
              Every connection is on one ticket, except where a trip says “Self-transfer possible”. The flight out and the flight home
              can be two tickets of different airlines. Tickets on which you would have to skip the last flight are left out.
            </p>
          </Section>
          <Section title="How deal scores work">
            <p>
              A trip gets a deal score once SkyWatch has its price from {plural(settings.min_baseline_days, 'earlier day')}. Until then
              it has a preview score, which compares its price per kilometre with similar trips.
            </p>
            <p>
              The deal score compares the current price with the usual price, the median of the lowest prices of the earlier days:{' '}
              {settings.clamp_pct}% below usual or more scores 100, the usual price 50, and {settings.clamp_pct}% above usual or more 0.
              When the cheapest date is over or sold out, the price jumps to the next date and counts as above usual until the usual
              price has followed.
            </p>
            <p>
              Alerts are sent for deal scores only, when a price seen in the newest scrape is at least {settings.alert_min_drop_pct}%
              below usual.
            </p>
            <p>
              <a href="#telemetry" className="link">
                How often prices are checked
              </a>
            </p>
          </Section>
        </div>
      </Sheet>
    </article>
  )
}
