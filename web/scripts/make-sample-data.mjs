#!/usr/bin/env node
/**
 * SkyWatch demo bundles (ARCHITECTURE.md §10.10, mode "demo"): summary.json, nations/{ISO2}.json and telemetry.json.
 *
 * The cities come from config/targets.json and the rules from the mirror of tests/fixtures/settings.yaml below.
 * Flights, prices, history and telemetry are made up and depend only on --now and --seed. The script exits 1 when
 * the data breaks one of its own rules (section 9). Without --force an existing summary.json is left as it is;
 * --force refuses to replace live bundles.
 *
 * Usage: node scripts/make-sample-data.mjs [--force] [--out DIR] [--now 2026-12-08T07:17:42Z] [--seed 319]
 */
import { existsSync, mkdirSync, readFileSync, readdirSync, renameSync, rmSync, writeFileSync } from 'node:fs'
import { dirname, join, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import { DEAL_TIERS, classifyTier, dealScore, round1, scoreColor } from '../src/lib/colors.ts'

const WEB = resolve(dirname(fileURLToPath(import.meta.url)), '..')

function fail(message) {
  console.error(`[sample-data] ${message}`)
  process.exit(1)
}

// ---------------------------------------------------------------- 1. arguments
const args = process.argv.slice(2)
const argValue = (name) => {
  const i = args.indexOf(name)
  return i >= 0 ? args[i + 1] : undefined
}
const FORCE = args.includes('--force')
const OUT = resolve(argValue('--out') ?? join(WEB, 'public', 'data'))
const SEED = Number(argValue('--seed') ?? 319)
const NOW_ARG = argValue('--now')
const NOW_MS = Math.floor((NOW_ARG === undefined ? Date.now() : Date.parse(NOW_ARG)) / 1000) * 1000
if (!Number.isInteger(SEED)) fail(`--seed needs an integer, got "${argValue('--seed')}"`)
if (!Number.isFinite(NOW_MS)) fail(`--now needs an ISO 8601 time, got "${NOW_ARG}"`)

const SUMMARY_PATH = join(OUT, 'summary.json')
if (existsSync(SUMMARY_PATH)) {
  let mode = 'unknown'
  try {
    mode = JSON.parse(readFileSync(SUMMARY_PATH, 'utf8')).mode
  } catch {
    // An unreadable summary.json counts as replaceable.
  }
  if (!FORCE) {
    console.log(`[sample-data] ${SUMMARY_PATH} exists (mode "${mode}"); left as it is. --force replaces demo bundles.`)
    process.exit(0)
  }
  if (mode === 'live') fail(`refusing --force: ${SUMMARY_PATH} holds live bundles`)
}

// ---------------------------------------------------------------- 2. settings (tests/fixtures/settings.yaml)
// The sections of tests/fixtures/settings.yaml that the bundles need. src/test/contract.test.ts compares them.
const SETTINGS = {
  origins: ['EWR', 'JFK', 'PHL', 'IAD', 'BWI', 'DCA'],
  home_areas: [['EWR', 'JFK'], ['PHL'], ['IAD', 'BWI', 'DCA']],
  search: { horizon_days: 365, min_lead_days: 1 },
  calendar: {
    name: 'GW spring 2027',
    note:
      'Winter break 2026-27 is not configured, so SkyWatch looks for no break trip in it. ' +
      'One entry under calendar.breaks in config/settings.yaml adds it.',
    terms: [{ id: 'spring-classes-2027', name: 'Spring classes', first_day: '2027-01-11', last_day: '2027-04-28' }],
    breaks: [
      { id: 'spring-2027', name: 'Spring break', first_day: '2027-03-04', last_day: '2027-03-14' },
      { id: 'postgrad-2027', name: 'After graduation', first_day: '2027-05-17', last_day: '2027-07-16' },
    ],
    blackouts: [
      { id: 'fall-finals-2026', name: 'Fall finals', first_day: '2026-12-11', last_day: '2026-12-17' },
      { id: 'spring-finals-2027', name: 'Spring finals', first_day: '2027-05-01', last_day: '2027-05-07' },
      { id: 'commencement-2027', name: 'Commencement weekend', first_day: '2027-05-13', last_day: '2027-05-16' },
    ],
  },
  trips: {
    return_slack_minutes: 45,
    first_day_from_hour: 5,
    class_day_from_hour: { IAD: 17, BWI: 17, DCA: 16 },
    long_weekend: { enabled: true, depart_weekday: 'THU', nights: 3, max_travel_minutes: 360 },
    break_8: { enabled: true, days_min: 8, days_max: 10, max_travel_minutes: 600 },
    break_11: { enabled: true, days_min: 11, days_max: 21, max_travel_minutes: 1440, return_slack_minutes: 0 },
  },
  kiwi: {
    max_requests_per_run: 250,
    min_gap_seconds: 3,
    max_error_streak: 5,
    self_transfer: ['BWN', 'PBH', 'VLI', 'MTS', 'HAH', 'MSU', 'HIR', 'DIL', 'INU', 'MAJ', 'PNI', 'TBU', 'TRW', 'FUN', 'BZV'],
  },
  state: { fare_ttl_hours: 168 },
  history: { min_baseline_days: 3, sparkline_days: 60 },
  scoring: { clamp_pct: 40 },
  alerts: { min_drop_pct: 20 },
  dashboard: { url: null },
  schedule: { cron: '17 * * * *', cadence_hours: 6, tolerance_minutes: 30 },
  telemetry: { max_runs: 60 },
}
const { terms: TERMS, breaks: BREAKS, blackouts: BLACKOUTS } = SETTINGS.calendar
const REQUIRED_DAYS = SETTINGS.history.min_baseline_days

const CATALOG = JSON.parse(readFileSync(join(WEB, '..', 'config', 'targets.json'), 'utf8'))
const NATIONS = CATALOG.nations
const CITIES = NATIONS.flatMap((nation) => nation.cities)
const originOf = (code) => CATALOG.origins.find((o) => o.iata === code) ?? fail(`${code} is not in config/targets.json`)
const ORIGINS = SETTINGS.origins.map(originOf)

// ---------------------------------------------------------------- 3. days, slots and trips (§5.1)
const MINUTE_MS = 60_000
const HOUR_MS = 60 * MINUTE_MS
const DAY_MS = 24 * HOUR_MS
const TTL_MS = SETTINGS.state.fare_ttl_hours * HOUR_MS
const TRIP_TYPES = ['long_weekend', 'break_8', 'break_11']
const WEEKDAYS = ['SUN', 'MON', 'TUE', 'WED', 'THU', 'FRI', 'SAT']

const dayMs = (day) => Date.parse(`${day}T00:00:00Z`)
const dayOf = (ms) => new Date(ms).toISOString().slice(0, 10)
const addDays = (day, n) => dayOf(dayMs(day) + n * DAY_MS)
const weekdayOf = (day) => WEEKDAYS[new Date(dayMs(day)).getUTCDay()]
/** The days from `first` to `last`, both included. */
const countDays = (first, last) => (dayMs(last) - dayMs(first)) / DAY_MS + 1
const isoUtc = (ms) => `${new Date(ms).toISOString().slice(0, 19)}Z`
const plural = (n, singular, many = `${singular}s`) => `${n} ${n === 1 ? singular : many}`
const sum = (values) => values.reduce((total, value) => total + value, 0)

const RUN_START = isoUtc(NOW_MS)
const TODAY = dayOf(NOW_MS)
const FIRST_DEPART = addDays(TODAY, SETTINGS.search.min_lead_days)
const LAST_RETURN = addDays(TODAY, SETTINGS.search.horizon_days)

const limitOut = (trip) => SETTINGS.trips[trip].max_travel_minutes ?? Infinity
const limitBack = (trip) => limitOut(trip) + (SETTINGS.trips[trip].return_slack_minutes ?? SETTINGS.trips.return_slack_minutes)
function daysRange(trip) {
  const { nights, days_min: low, days_max: high } = SETTINGS.trips[trip]
  return trip === 'long_weekend' ? [nights + 1, nights + 1] : [low, high]
}
function daysLabel(trip) {
  const [low, high] = daysRange(trip)
  return low < high ? `${low}+ days` : plural(low, 'day')
}

/** The local hour from which a trip may take off at a home airport on its first day: some have a later one for class days.
 *  A first day that lies in a term is a Thursday here, and so a class day unless a break began before it. */
function firstHour(day, home) {
  const { first_day_from_hour: usual, class_day_from_hour: ownHours } = SETTINGS.trips
  const inTerm = TERMS.some((term) => term.first_day <= day && day <= term.last_day)
  const inBreak = BREAKS.some((b) => b.first_day < day && day <= b.last_day)
  return inTerm && !inBreak ? (ownHours[home] ?? usual) : usual
}

/** The date pairs of a slot: the day you leave home and the day you are back. `window` is its break, if it has one. */
function slotOptions(trip, window) {
  const weekday = SETTINGS.trips[trip].depart_weekday
  const [low, high] = daysRange(trip)
  const first = window && window.first_day > FIRST_DEPART ? window.first_day : FIRST_DEPART
  const last = window && window.last_day < LAST_RETURN ? window.last_day : LAST_RETURN
  const options = []
  for (let depart = first; depart <= last; depart = addDays(depart, 1)) {
    if (weekday && weekdayOf(depart) !== weekday) continue
    for (let days = low; days <= high; days++) {
      const back = addDays(depart, days - 1)
      if (back <= last && !BLACKOUTS.some((b) => b.first_day <= back && depart <= b.last_day)) options.push([depart, back])
    }
  }
  return options
}

const SLOTS = [['long_weekend', null], ...BREAKS.flatMap((window) => [['break_8', window], ['break_11', window]])]
  .filter(([trip]) => SETTINGS.trips[trip].enabled)
  .map(([trip, window]) => ({
    id: window ? `${trip}@${window.id}` : trip,
    trip,
    break_id: window?.id ?? null,
    label: window ? `${window.name}, ${daysLabel(trip)}` : 'Long weekend',
    options: slotOptions(trip, window),
  }))
  .filter((slot) => slot.options.length > 0)

const RADIANS = Math.PI / 180
function distanceKm(a, b) {
  const half = (degrees) => Math.sin((degrees * RADIANS) / 2) ** 2
  const h = half(b.lat - a.lat) + Math.cos(a.lat * RADIANS) * Math.cos(b.lat * RADIANS) * half(b.lon - a.lon)
  return 2 * 6371.0088 * Math.asin(Math.min(1, Math.sqrt(h)))
}
const minTravelMinutes = (km) => Math.floor(60 * (km / 900 + 0.4) + 0.5)
function cityFacts(city) {
  const km = Math.min(...ORIGINS.map((origin) => distanceKm(origin, city)))
  const minutes = minTravelMinutes(km)
  return { km, minutes, eligible: TRIP_TYPES.filter((trip) => SETTINGS.trips[trip].enabled && minutes <= limitOut(trip)) }
}
const FACTS = new Map(CITIES.map((city) => [city.code, cityFacts(city)]))

/** One trip per active slot and city close enough for it, in nation, city and slot order. */
const UNIVERSE = NATIONS.flatMap((nation) =>
  nation.cities.flatMap((city) =>
    SLOTS.filter((slot) => FACTS.get(city.code).eligible.includes(slot.trip)).map((slot) => ({
      key: `${city.code}:${slot.id}`,
      nation,
      city,
      slot,
      km: FACTS.get(city.code).km,
      selfTransfer: SETTINGS.kiwi.self_transfer.includes(city.code),
    })),
  ),
)

// ---------------------------------------------------------------- 4. chance
/** A random stream of its own for each label (mulberry32), so that a new draw for one trip changes no other trip. */
function makeRng(label) {
  let state = 2166136261
  for (const char of `${SEED}:${label}`) state = Math.imul(state ^ char.charCodeAt(0), 16777619)
  const next = () => {
    state = (state + 0x6d2b79f5) | 0
    let t = Math.imul(state ^ (state >>> 15), 1 | state)
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296
  }
  const int = (lo, hi) => lo + Math.floor((hi - lo + 1) * next())
  return {
    next,
    int,
    between: (lo, hi) => lo + (hi - lo) * next(),
    chance: (p) => next() < p,
    gauss: () => Math.sqrt(-2 * Math.log(1 - next())) * Math.cos(2 * Math.PI * next()),
    pick: (items) => items[int(0, items.length - 1)],
    /** One value of [value, weight] pairs. */
    weighted: (mix) => {
      let left = next() * sum(mix.map(([, weight]) => weight))
      return (mix.find(([, weight]) => (left -= weight) < 0) ?? mix[mix.length - 1])[0]
    },
    /** Up to `count` different items, in random order. */
    sample: (items, count) => {
      const rest = [...items]
      return Array.from({ length: Math.min(count, rest.length) }, () => rest.splice(int(0, rest.length - 1), 1)[0])
    },
  }
}

// ---------------------------------------------------------------- 5. made-up flights
/** Airports where a trip changes planes, with an airline that is at home there. */
const HUBS = {
  MIA: { lat: 25.79, lon: -80.29, airline: 'American Airlines' },
  PTY: { lat: 9.07, lon: -79.38, airline: 'Copa Airlines' },
  BOG: { lat: 4.7, lon: -74.15, airline: 'Avianca' },
  LIM: { lat: -12.02, lon: -77.11, airline: 'LATAM Airlines' },
  LAX: { lat: 33.94, lon: -118.41, airline: 'Delta Air Lines' },
  HNL: { lat: 21.32, lon: -157.92, airline: 'Hawaiian Airlines' },
  NAN: { lat: -17.76, lon: 177.44, airline: 'Fiji Airways' },
  KEF: { lat: 63.98, lon: -22.61, airline: 'Icelandair' },
  DUB: { lat: 53.42, lon: -6.27, airline: 'Aer Lingus' },
  LHR: { lat: 51.47, lon: -0.45, airline: 'British Airways' },
  LIS: { lat: 38.78, lon: -9.14, airline: 'TAP Air Portugal' },
  CDG: { lat: 49.01, lon: 2.55, airline: 'Air France' },
  FRA: { lat: 50.03, lon: 8.57, airline: 'Lufthansa' },
  IST: { lat: 41.26, lon: 28.74, airline: 'Turkish Airlines' },
  CMN: { lat: 33.37, lon: -7.59, airline: 'Royal Air Maroc' },
  ADD: { lat: 8.98, lon: 38.8, airline: 'Ethiopian Airlines' },
  DOH: { lat: 25.27, lon: 51.61, airline: 'Qatar Airways' },
  ICN: { lat: 37.46, lon: 126.44, airline: 'Korean Air' },
  HND: { lat: 35.55, lon: 139.78, airline: 'ANA' },
  TPE: { lat: 25.08, lon: 121.23, airline: 'EVA Air' },
}
/** The hubs on the way to a region, in the order of the way out. */
const HUBS_TO = {
  'South America': ['MIA', 'PTY', 'BOG', 'LIM'],
  'Central America': ['MIA', 'PTY'],
  Caribbean: ['MIA', 'PTY'],
  Oceania: ['LAX', 'HNL', 'NAN'],
  Europe: ['KEF', 'DUB', 'LHR', 'LIS', 'CDG', 'FRA'],
  'Middle East & Caucasus': ['LHR', 'FRA', 'IST'],
  'Central Asia': ['LHR', 'FRA', 'IST'],
  'South Asia': ['LHR', 'FRA', 'IST', 'DOH'],
  'East Asia': ['LAX', 'HND', 'ICN'],
  'Southeast Asia': ['LAX', 'HND', 'ICN', 'TPE'],
  'North Africa': ['LIS', 'CDG', 'FRA'],
  'West Africa': ['LIS', 'CDG', 'CMN'],
  'Central Africa': ['LIS', 'CDG', 'ADD'],
  'East Africa': ['CDG', 'DOH', 'ADD'],
  'Southern Africa': ['LHR', 'DOH', 'ADD'],
}
const HOME_AIRLINES = ['United Airlines', 'Delta Air Lines', 'American Airlines', 'JetBlue']
/** The other big airport of a hub: a self-transfer can go from one to the other. */
const SECOND_AIRPORT = { LHR: 'LGW', CDG: 'ORY', HND: 'NRT' }
/** Personal item, cabin bag and checked bag; null when the source does not say. */
const BAG_MIX = [[null, 8], [[0, 0, 0], 5], [[1, 0, 0], 40], [[1, 1, 0], 25], [[1, 1, 1], 14], [[1, 1, 2], 8]]
const SEASON = [0.9, 0.88, 0.96, 0.98, 1.02, 1.12, 1.15, 1.1, 0.98, 0.94, 0.92, 1.12] // January to December
const TYPE_PRICE = { long_weekend: 1, break_8: 1.08, break_11: 1.14 }

const clocks = new Map()
/** "YYYY-MM-DDTHH:MM" on the clocks of a time zone; sv-SE writes a date and a time this way. */
function localTime(ms, tz) {
  if (!clocks.has(tz)) clocks.set(tz, new Intl.DateTimeFormat('sv-SE', { timeZone: tz, dateStyle: 'short', timeStyle: 'short' }))
  return clocks.get(tz).format(ms).replace(' ', 'T')
}

/** The minutes, stops and airlines of the way out. A tight limit leaves no time for a change of planes. */
function drawRoute(rng, trip, home, limit) {
  const { city, nation } = trip
  const km = distanceKm(home, city)
  const hubs = HUBS_TO[nation.region].filter((code) => !city.airports.includes(code))
  const ownAirline = city.airports.map((code) => HUBS[code]?.airline).find(Boolean)
  // Beyond 8,000 km only an airline of the city itself flies nonstop, and nobody does beyond 12,000 km.
  const nonstop = rng.chance(km < 8000 ? 0.45 : ownAirline && km < 12000 ? 0.4 : 0)
  const changes = nonstop ? 0 : rng.chance(km < 8000 ? 0.08 : 0.4) ? 2 : 1
  const first = rng.int(0, Math.max(0, hubs.length - changes))
  const via = hubs.slice(first, first + changes)
  const waits = via.map(() => rng.int(9, 60) * 5)
  const shortest = () => {
    const points = [home, ...via.map((code) => HUBS[code]), city]
    const flying = points.slice(1).map((point, i) => minTravelMinutes(distanceKm(points[i], point)))
    return Math.ceil((sum(flying) + sum(waits.slice(0, via.length))) / 5) * 5
  }
  while (via.length > (km < 12000 ? 0 : 1) && shortest() > limit) via.pop()
  const flown = via.length === 0 ? [ownAirline ?? rng.pick(HOME_AIRLINES)] : via.map((code) => HUBS[code].airline)
  if (via.length > 0 && rng.chance(0.4)) flown.unshift(rng.pick(HOME_AIRLINES))
  const changesAirport = (code) => trip.selfTransfer && SECOND_AIRPORT[code] && rng.chance(0.5)
  return {
    minutes: Math.min(limit, shortest() + rng.int(1, 8) * 5),
    stops: via.map((code) => (changesAirport(code) ? `${SECOND_AIRPORT[code]}/${code}` : code)),
    airlines: rng.chance(0.06) ? [] : [...new Set(flown)],
  }
}

function drawPrice(rng, trip, depart) {
  const level = makeRng(`level:${trip.city.code}`).between(0.82, 1.25)
  const usual = (150 + 0.068 * trip.km) * level * TYPE_PRICE[trip.slot.trip] * SEASON[Number(depart.slice(5, 7)) - 1]
  return Math.max(89, Math.round(usual * (1 + 0.06 * rng.gauss())))
}

/**
 * A round trip on one date pair of the trip. The take-off and the landing at home lie inside their days, and the
 * times abroad follow from the minutes, so the dates always fit.
 */
function drawOffer(rng, trip, [depart, back]) {
  const type = trip.slot.trip
  const home = rng.pick(ORIGINS.filter((origin) => minTravelMinutes(distanceKm(origin, trip.city)) <= limitOut(type)))
  const homeAgain = originOf(rng.pick(SETTINGS.home_areas.find((area) => area.includes(home.iata))))
  const abroad = () => ({ iata: rng.chance(0.85) ? trip.city.airports[0] : rng.pick(trip.city.airports), tz: trip.city.tz })
  const flight = (from, to, departs, route) => ({
    from: from.iata,
    to: to.iata,
    departs: localTime(departs, from.tz),
    arrives: localTime(departs + route.minutes * MINUTE_MS, to.tz),
    ...route,
  })

  // From the first hour of the first day to 22:00. New York is 5 hours behind UTC, in summer 4.
  const takeOff = dayMs(depart) + rng.int((firstHour(depart, home.iata) + 5) * 12, 27 * 12) * 5 * MINUTE_MS
  const outbound = flight(home, abroad(), takeOff, drawRoute(rng, trip, home, limitOut(type)))

  // A landing about every 20 minutes from 6:00 to 22:55, without the ones that need a take-off in the early morning.
  const airportBack = abroad()
  const { minutes, stops, airlines } = drawRoute(rng, trip, homeAgain, limitBack(type))
  const routeBack = { minutes, stops: stops.reverse(), airlines: airlines.reverse() }
  const flightsBack = Array.from({ length: 51 }, (_, i) => {
    const landing = dayMs(back) + (11 * 12 + 4 * i + rng.int(0, 3)) * 5 * MINUTE_MS
    return flight(airportBack, homeAgain, landing - minutes * MINUTE_MS, routeBack)
  }).filter(({ departs }) => {
    const hour = Number(departs.slice(11, 13))
    return (hour < 2 || hour >= 6) && (type !== 'long_weekend' || departs.startsWith(back))
  })
  // From the far side of the date line a flight can land the day before it takes off. Few trips have one, so it is taken.
  const landsDayBefore = flightsBack.filter(({ departs }) => departs.slice(0, 10) > back)
  const overnight = flightsBack.filter(({ departs }) => departs.slice(0, 10) < back)
  const likely = overnight.length > 0 && rng.chance(0.4) ? overnight : flightsBack
  const inbound = rng.pick(landsDayBefore.length > 0 ? landsDayBefore : likely)

  const bags = rng.weighted(BAG_MIX)
  return {
    price: drawPrice(rng, trip, depart),
    outbound,
    inbound,
    bags: bags && { personal_item: bags[0], cabin_bag: bags[1], checked_bag: bags[2] },
  }
}

/** One to five offers, each with another departure day: the cheapest first, then the fastest, then the earliest. */
function drawOffers(rng, trip) {
  const { options } = trip.slot
  const minutes = (offer) => offer.outbound.minutes + offer.inbound.minutes
  return rng
    .sample([...new Set(options.map(([depart]) => depart))], rng.int(1, 5))
    .sort()
    .map((day) => drawOffer(rng, trip, rng.pick(options.filter(([depart]) => depart === day))))
    .sort((a, b) => a.price - b.price || minutes(a) - minutes(b))
}

// ---------------------------------------------------------------- 6. made-up results (§7.1 to §7.5)
/** What the last check of a trip gave: a price, or the reason why there is none. */
const RESULT_MIX = [['priced', 76], ['no_itinerary', 12], ['lookup_failed', 4], ['stale', 4], ['not_checked', 4]]
const CHECKED_PER_RUN = 130
const isAnswered = (result) => result === 'priced' || result === 'no_itinerary'

/** Special runs by their place before the newest one; every other run went well. */
const SPECIAL_RUNS = {
  7: { stop: 'http_block', checked: 31 },
  14: { stop: 'error_streak', checked: 0, errors: SETTINGS.kiwi.max_error_streak },
  21: { failure: "internal error: KeyError: 'REK'" },
  28: { stop: 'error_streak', checked: 58, errors: SETTINGS.kiwi.max_error_streak + 1 },
}

/** The starts of the runs, newest first: --now, then about three a day at minute 17 to 26. */
function drawStarts() {
  const rng = makeRng('starts')
  const starts = [NOW_MS]
  let hour = Math.floor(NOW_MS / HOUR_MS)
  while (starts.length < SETTINGS.telemetry.max_runs) {
    hour -= rng.int(7, 9)
    starts.push(hour * HOUR_MS + rng.int(17, 26) * MINUTE_MS + rng.int(0, 59) * 1000)
  }
  return starts
}
const STARTS = drawStarts()
const EARLIER_CHECKS = STARTS.filter((_, i) => i > 0 && SPECIAL_RUNS[i]?.checked !== 0)
const RECENT_CHECKS = EARLIER_CHECKS.filter((ms) => NOW_MS - ms <= TTL_MS)
const OLD_CHECKS = EARLIER_CHECKS.filter((ms) => NOW_MS - ms > TTL_MS)

function baselineStats(prices) {
  if (prices.length === 0) return null
  const sorted = [...prices].sort((a, b) => a - b)
  const quantile = (q) => {
    const at = q * (sorted.length - 1)
    const low = sorted[Math.floor(at)]
    return low + (sorted[Math.ceil(at)] - low) * (at % 1)
  }
  return {
    median: round1(quantile(0.5)),
    p25: round1(quantile(0.25)),
    min: sorted[0],
    max: sorted[sorted.length - 1],
    sample_days: sorted.length,
  }
}

/** The daily lowest prices up to the day of the last price, around a usual price that gives deals of every tier. */
function drawSeries(rng, lastDay, lastPrice) {
  const usual = lastPrice / (1 - Math.max(-45, Math.min(45, 3 + 17 * rng.gauss())) / 100)
  const days = rng.chance(0.65) ? rng.int(4, 45) : rng.int(1, 3)
  const series = new Map()
  for (let ago = days - 1; ago > 0; ago--) {
    if (rng.chance(0.9)) series.set(addDays(lastDay, -ago), Math.round(usual * (1 + 0.04 * rng.gauss())))
  }
  return series.set(lastDay, lastPrice)
}

/** The trip with its last check, its offers, its price history and its deal score. */
function drawTrip(trip, result, inNewestRun) {
  const rng = makeRng(`trip:${trip.key}`)
  const offers = result === 'priced' ? drawOffers(rng, trip) : []
  let checked = null
  if (inNewestRun) checked = NOW_MS
  // Most of the other trips were checked in one of the runs just before.
  else if (isAnswered(result)) checked = RECENT_CHECKS[Math.floor(RECENT_CHECKS.length * rng.next() ** 2)]
  else if (result === 'stale' || (result === 'lookup_failed' && rng.chance(0.5))) checked = rng.pick(OLD_CHECKS)

  let series = new Map()
  if (offers.length > 0) series = drawSeries(rng, dayOf(checked), offers[0].price)
  else if (checked !== null && rng.chance(0.6)) {
    const lastDay = addDays(dayOf(checked), result === 'no_itinerary' ? -rng.int(1, 9) : 0)
    series = drawSeries(rng, lastDay, drawPrice(rng, trip, trip.slot.options[0][0]))
  }
  const baseline = baselineStats([...series].filter(([day]) => day < TODAY).map(([, price]) => price))
  const verified = offers.length > 0 && baseline !== null && baseline.sample_days >= REQUIRED_DAYS
  const drop = verified ? round1(((baseline.median - offers[0].price) * 100) / baseline.median) : null
  const score = verified ? dealScore(drop, SETTINGS.scoring.clamp_pct) : null
  return {
    ...trip,
    status: verified ? 'VERIFIED' : offers.length > 0 ? 'WARMING_UP' : 'NO_DATA',
    reason: offers.length > 0 ? null : result,
    offers,
    checked,
    failed: result === 'lookup_failed' || (offers.length > 0 && !inNewestRun && rng.chance(0.03)),
    series,
    baseline,
    sampleDays: baseline?.sample_days ?? 0,
    scores: {
      drop_pct: drop,
      deal_score: score,
      tier: verified ? classifyTier(drop) : null,
      color: verified ? scoreColor(score) : null,
      provisional_value_score: null,
      provisional_color: null,
    },
  }
}

/** The preview score (§7.5): how few trips of the same type and distance band cost less per kilometre. */
function addPreviewScores(priced) {
  const perKm = (t) => t.offers[0].price / Math.max(t.km, 1)
  const band = (t) => [2500, 5000, 7500, 10000, 12500].filter((edge) => edge <= t.km).length
  for (const t of priced) {
    const sameType = priced.filter((p) => p.slot.trip === t.slot.trip)
    const sameBand = sameType.filter((p) => band(p) === band(t))
    const peers = sameBand.length >= 5 ? sameBand : sameType
    const others = peers.length - 1
    const cheaper = peers.filter((p) => perKm(p) < perKm(t)).length
    const equal = peers.filter((p) => perKm(p) === perKm(t)).length - 1
    // In tenths and whole numbers, so that a tie rounds up as in skywatch.scoring.
    const tenths = others === 0 ? 500 : Math.floor((1000 * (2 * others - 2 * cheaper - equal) + others) / (2 * others))
    t.scores.provisional_value_score = tenths / 10
    t.scores.provisional_color = scoreColor(tenths / 10)
  }
}

const hasFare = (t) => t.offers.length > 0
const RESULTS = new Map(UNIVERSE.map(({ key }) => [key, makeRng(`result:${key}`).weighted(RESULT_MIX)]))
const NEWEST = new Set(
  makeRng('newest run').sample(UNIVERSE.map((trip) => trip.key).filter((key) => isAnswered(RESULTS.get(key))), CHECKED_PER_RUN),
)
const TRIPS = UNIVERSE.map((trip) => drawTrip(trip, RESULTS.get(trip.key), NEWEST.has(trip.key)))
addPreviewScores(TRIPS.filter(hasFare))

// ---------------------------------------------------------------- 7. bundles (§7.6, §9.1, §9.2)
/** The item with the highest value; a tie keeps the first, and an empty list gives null. */
const top = (items, value) => items.reduce((best, item) => (best === null || value(item) > value(best) ? item : best), null)
const pickCheapest = (trips) => top(trips.filter(hasFare), (t) => -t.offers[0].price)
const pickBestDeal = (trips) => top(trips.filter((t) => t.status === 'VERIFIED'), (t) => t.scores.deal_score)
const pickCityBest = (trips) => pickBestDeal(trips) ?? pickCheapest(trips)
const bestStatus = (trips) => ['VERIFIED', 'WARMING_UP'].find((status) => trips.some((t) => t.status === status)) ?? 'NO_DATA'
const nationCoverage = (trips) => (bestStatus(trips) === 'VERIFIED' ? 'LIVE' : bestStatus(trips))
const isAlertGrade = (t) => t.status === 'VERIFIED' && t.scores.drop_pct >= SETTINGS.alerts.min_drop_pct
const isGatewayNation = (nation) => nation.is_gateway || nation.cities.some((city) => city.is_gateway)
const count = (items, test) => items.filter(test).length
const tripsOf = (city) => TRIPS.filter((t) => t.city === city)
const nationTrips = (nation) => TRIPS.filter((t) => t.nation === nation)

/** The link of skywatch.links: a round trip on two take-off days between all home airports and all airports of a city. */
function googleFlightsLink(airports, depart, back) {
  const varint = (n) => (n > 0x7f ? [(n & 0x7f) | 0x80, ...varint(n >>> 7)] : [n])
  const number = (field, value) => [...varint(field << 3), ...varint(value)]
  const bytes = (field, payload) => [...varint((field << 3) | 2), ...varint(payload.length), ...payload]
  const text = (field, value) => bytes(field, [...Buffer.from(value, 'utf8')])
  const places = (field, codes) => codes.flatMap((code) => bytes(field, [...number(1, 1), ...text(2, code)]))
  const way = (day, from, to) => bytes(3, [...text(2, day), ...places(13, from), ...places(14, to)])
  const message = [
    ...number(1, 28),
    ...number(2, 2),
    ...way(depart, SETTINGS.origins, airports),
    ...way(back, airports, SETTINGS.origins),
    ...[8, 9, 14, 19].flatMap((field) => number(field, 1)),
  ]
  return `https://www.google.com/travel/flights?tfs=${Buffer.from(message).toString('base64url')}&hl=en&gl=us&curr=USD`
}

const tripName = (t) => ({ key: t.key, slot: t.slot.id, trip: t.slot.trip, break_id: t.slot.break_id, label: t.slot.label })
function priceAndDates(offer) {
  const depart = offer.outbound.departs.slice(0, 10)
  const back = offer.inbound.arrives.slice(0, 10)
  return { price_usd: offer.price, depart_date: depart, return_date: back, days: countDays(depart, back) }
}
const originAndStops = ({ outbound, inbound }) => ({
  origin: outbound.from,
  stops: Math.max(outbound.stops.length, inbound.stops.length),
})

function tripRef(t) {
  if (t === null) return null
  return {
    ...tripName(t),
    city: t.city.code,
    city_name: t.city.name,
    iso2: t.nation.iso2,
    nation: t.nation.name,
    status: t.status,
    ...priceAndDates(t.offers[0]),
    ...originAndStops(t.offers[0]),
    observed_at: isoUtc(t.checked),
    sample_days: t.sampleDays,
    scores: t.scores,
  }
}

function fareView(t) {
  const [{ outbound, inbound, bags }] = t.offers
  return {
    ...priceAndDates(t.offers[0]),
    outbound,
    inbound,
    bags,
    source: 'demo',
    observed_at: isoUtc(t.checked),
    booking_link: null,
    google_flights_link: googleFlightsLink(t.city.airports, outbound.departs.slice(0, 10), inbound.departs.slice(0, 10)),
  }
}

/** The last sparkline_days days up to today, from the first one with a price. */
function sparkline(series) {
  const length = SETTINGS.history.sparkline_days
  const days = Array.from({ length }, (_, i) => addDays(TODAY, i + 1 - length))
  const first = days.findIndex((day) => series.has(day))
  return first < 0 ? null : { start: days[first], values: days.slice(first).map((day) => series.get(day) ?? null) }
}

const tripDetail = (t, isBest) => ({
  ...tripName(t),
  status: t.status,
  no_data_reason: t.reason,
  fare: hasFare(t) ? fareView(t) : null,
  alternatives: t.offers.slice(1).map((offer) => ({ ...priceAndDates(offer), ...originAndStops(offer), booking_link: null })),
  baseline: t.baseline,
  sample_days: t.sampleDays,
  required_days: REQUIRED_DAYS,
  scores: t.scores,
  is_best: isBest,
  sparkline: sparkline(t.series),
  checked_at: t.checked === null ? null : isoUtc(t.checked),
  max_travel_minutes: SETTINGS.trips[t.slot.trip].max_travel_minutes,
  self_transfer: t.selfTransfer,
})

function cityDetail(city) {
  const trips = tripsOf(city)
  const best = pickCityBest(trips)
  const { km, minutes, eligible } = FACTS.get(city.code)
  return {
    code: city.code,
    name: city.name,
    lat: city.lat,
    lon: city.lon,
    airports: city.airports,
    is_gateway: city.is_gateway,
    gateway_note: city.gateway_note,
    located_in_iso2: city.located_in_iso2,
    distance_km: round1(km),
    min_travel_minutes: minutes,
    eligible,
    status: bestStatus(trips),
    best: tripRef(best),
    trips: trips.map((t) => tripDetail(t, t === best)),
  }
}

function nationSummary(nation) {
  const trips = nationTrips(nation)
  const priced = trips.filter(hasFare)
  const cheapestOf = (type) => pickCheapest(trips.filter((t) => t.slot.trip === type))
  return {
    iso2: nation.iso2,
    name: nation.name,
    region: nation.region,
    continent: nation.continent,
    centroid: { lat: nation.centroid.lat, lon: nation.centroid.lon },
    is_gateway: isGatewayNation(nation),
    gateway_note: nation.gateway_note ?? nation.cities.find((city) => city.is_gateway)?.gateway_note ?? null,
    restricted: nation.restricted,
    restriction_note: nation.restriction_note,
    coverage: nationCoverage(trips),
    city_count: nation.cities.length,
    cities: nation.cities.map((city) => city.code),
    trips_total: trips.length,
    trips_with_fares: priced.length,
    trips_verified: count(trips, (t) => t.status === 'VERIFIED'),
    warmup_days: Math.max(0, ...priced.map((t) => t.sampleDays)),
    cheapest: tripRef(pickCheapest(trips)),
    best_deal: tripRef(pickBestDeal(trips)),
    by_trip: Object.fromEntries(TRIP_TYPES.map((type) => [type, tripRef(cheapestOf(type))])),
  }
}

function calendarBlock() {
  const windowView = (window) => ({ ...window, days: countDays(window.first_day, window.last_day) })
  return {
    name: SETTINGS.calendar.name,
    today: TODAY,
    first_depart: FIRST_DEPART,
    last_return: LAST_RETURN,
    trip_types: TRIP_TYPES.map((trip) => {
      const { enabled, depart_weekday: weekday, max_travel_minutes: limit } = SETTINGS.trips[trip]
      return {
        trip,
        label: trip === 'long_weekend' ? 'Long weekend' : `Break, ${daysLabel(trip)}`,
        enabled,
        depart_weekday: weekday ?? null,
        days_min: daysRange(trip)[0],
        days_max: daysRange(trip)[1],
        max_travel_minutes: limit,
        return_max_travel_minutes: limit === null ? null : limitBack(trip),
      }
    }),
    terms: TERMS.map(windowView),
    breaks: BREAKS.map(windowView),
    blackouts: BLACKOUTS.map(windowView),
    note: SETTINGS.calendar.note,
    slots: SLOTS.map(({ options, ...slot }) => ({
      ...slot,
      first_depart: options[0][0],
      last_return: options.map(([, back]) => back).sort().at(-1),
      options: options.length,
    })),
  }
}

const nationStatus = NATIONS.map((nation) => nationCoverage(nationTrips(nation)))
const COVERAGE = {
  nations_total: NATIONS.length,
  live: count(nationStatus, (status) => status === 'LIVE'),
  warming_up: count(nationStatus, (status) => status === 'WARMING_UP'),
  no_data: count(nationStatus, (status) => status === 'NO_DATA'),
  gateway_mapped: count(NATIONS, isGatewayNation),
  cities_total: CITIES.length,
  trips_total: TRIPS.length,
  trips_with_fares: count(TRIPS, hasFare),
  trips_verified: count(TRIPS, (t) => t.status === 'VERIFIED'),
  trips_warming: count(TRIPS, (t) => t.status === 'WARMING_UP'),
}
const maturityPct = (coverage) =>
  coverage.trips_with_fares ? round1((100 * coverage.trips_verified) / coverage.trips_with_fares) : 0

function summaryBundle() {
  const mean = (values) => Number((sum(values) / values.length).toFixed(4))
  return {
    schema_version: 2,
    mode: 'demo',
    generated_at: RUN_START,
    settings: {
      origins: SETTINGS.origins,
      home_areas: SETTINGS.home_areas,
      horizon_days: SETTINGS.search.horizon_days,
      first_day_from_hour: SETTINGS.trips.first_day_from_hour,
      searches_per_scrape: SETTINGS.kiwi.max_requests_per_run,
      fare_ttl_hours: SETTINGS.state.fare_ttl_hours,
      min_baseline_days: REQUIRED_DAYS,
      alert_min_drop_pct: SETTINGS.alerts.min_drop_pct,
      clamp_pct: SETTINGS.scoring.clamp_pct,
      cadence_hours: SETTINGS.schedule.cadence_hours,
      cron: SETTINGS.schedule.cron,
      dashboard_url: SETTINGS.dashboard.url,
    },
    origins: ORIGINS.map(({ iata, name, short_name, metro, lat, lon }) => ({
      iata, name, short_name, metro, lat, lon,
      class_day_from_hour: SETTINGS.trips.class_day_from_hour[iata] ?? null,
    })),
    home: { lat: mean(ORIGINS.map((o) => o.lat)), lon: mean(ORIGINS.map((o) => o.lon)) },
    calendar: calendarBlock(),
    stats: {
      nations_total: COVERAGE.nations_total,
      cities_total: COVERAGE.cities_total,
      trips_total: COVERAGE.trips_total,
      trips_with_fares: COVERAGE.trips_with_fares,
      trips_verified: COVERAGE.trips_verified,
      trips_warming: COVERAGE.trips_warming,
      nations_live: COVERAGE.live,
      nations_warming: COVERAGE.warming_up,
      nations_no_data: COVERAGE.no_data,
      nations_gateway: COVERAGE.gateway_mapped,
      baseline_maturity_pct: maturityPct(COVERAGE),
      deals_count: count(TRIPS, (t) => DEAL_TIERS.has(t.scores.tier)),
      alert_grade_count: count(TRIPS, isAlertGrade),
      cheapest: tripRef(pickCheapest(TRIPS)),
      best_deal: tripRef(pickBestDeal(TRIPS)),
    },
    nations: NATIONS.map(nationSummary),
    globe: {
      points: NATIONS.flatMap((nation) =>
        nation.cities.map((city) => ({
          city: city.code,
          city_name: city.name,
          iso2: nation.iso2,
          nation: nation.name,
          lat: city.lat,
          lon: city.lon,
          is_gateway: city.is_gateway,
          eligible: FACTS.get(city.code).eligible,
          status: bestStatus(tripsOf(city)),
          best: tripRef(pickCityBest(tripsOf(city))),
        })),
      ),
      arcs: TRIPS.filter(hasFare).map((t) => ({ ...tripRef(t), is_city_best: t === pickCityBest(tripsOf(t.city)) })),
    },
  }
}

// ---------------------------------------------------------------- 8. telemetry (§6.2, §15)
function latencyStats(samples) {
  const sorted = [...samples].sort((a, b) => a - b)
  const n = sorted.length
  if (n === 0) return { n: 0, avg: 0, p50: 0, p95: 0, max: 0 }
  const rank = (p) => sorted[Math.ceil((p * n) / 100) - 1]
  return { n, avg: Math.round(sum(sorted) / n), p50: rank(50), p95: rank(95), max: sorted[n - 1] }
}

/** One run: `index` 0 is the newest one, which checked the trips of NEWEST. */
function runRecord(start, index) {
  const rng = makeRng(`run:${index}`)
  const special = SPECIAL_RUNS[index] ?? {}
  const newest = index === 0 ? TRIPS.filter((t) => t.checked === NOW_MS) : null
  const checked = newest?.length ?? special.checked ?? Math.min(TRIPS.length, rng.int(122, CHECKED_PER_RUN + 2))
  const priced = newest ? count(newest, hasFare) : Math.round(checked * rng.between(0.74, 0.84))
  const errors = special.errors ?? rng.int(0, 2)
  const invalid = special.stop ? 0 : rng.int(0, 1)
  // A trip takes about two searches: a long range of days is asked for in parts.
  const answered = Math.min(SETTINGS.kiwi.max_requests_per_run - errors - invalid, Math.round(checked * 1.9))
  const found = Math.max(priced, Math.round(answered * rng.between(0.52, 0.64)))
  const attempted = answered + invalid + errors
  const stop = special.stop ?? (checked === TRIPS.length ? 'all_checked' : 'request_budget')

  // Two requests open the session, and one that is blocked is no search.
  const blocked = stop === 'http_block' ? 1 : 0
  const total = 2 + attempted + blocked
  const samples = Array.from({ length: total }, () => rng.int(280, 1250) + (rng.chance(0.06) ? rng.int(400, 3200) : 0))
  const latency = latencyStats(samples)
  const seconds = SETTINGS.kiwi.min_gap_seconds * (total - 1) + sum(samples) / 1000
  const duration = Math.ceil(seconds) + rng.int(3, 9)
  const requests = { total, ok: total - errors - blocked, errors: errors + blocked, http_429: 0 }

  const notes = []
  if (blocked) notes.push(`HTTP 403 from the source after ${plural(total, 'request')}`)
  if (stop === 'error_streak') notes.push(`${plural(SETTINGS.kiwi.max_error_streak, 'failed request')} in a row; last: HTTP 502`)
  const reasons = special.failure ? [special.failure] : []
  if (blocked) reasons.push(`kiwi blocked the run: ${stop} after ${plural(total, 'request')}`)
  if (stop === 'error_streak') reasons.push(`kiwi failed: ${notes[0]}`)
  if (answered > 0 && index % 4 > 0) notes.push(`${plural(rng.int(20, 90), 'itinerary', 'itineraries')} skipped (hidden-city tickets)`)

  // Fewer trips had a deal score in the older runs.
  const verified = Math.round(COVERAGE.trips_verified * Math.max(0, 1 - index / 45))
  const live = Math.min(verified, Math.round(COVERAGE.live * Math.max(0, 1 - index / 45)))
  const coverage = {
    ...COVERAGE,
    live,
    warming_up: COVERAGE.live + COVERAGE.warming_up - live,
    trips_verified: verified,
    trips_warming: COVERAGE.trips_with_fares - verified,
  }
  const possible = special.failure ? 0 : Math.min(8, priced, verified)
  const deals = newest ? count(newest, isAlertGrade) : rng.int(0, possible)
  const stages = { lookups: { requests: total, trips_checked: checked, trips_priced: priced } }
  if (!special.failure) {
    stages.engine = { trips: TRIPS.length, with_fare: coverage.trips_with_fares, verified, fresh: priced }
    stages.alerts = { candidates: deals, new: deals, sent: 0 }
  }
  return {
    run_id: isoUtc(start),
    started_at: isoUtc(start),
    finished_at: isoUtc(start + duration * 1000),
    duration_s: duration,
    mode: 'demo',
    status: special.failure ? 'ERROR' : reasons.length > 0 ? 'DEGRADED' : 'HEALTHY',
    reasons,
    requests,
    latency_ms: latency,
    by_provider: { kiwi: { status: blocked ? 'blocked' : answered > 0 ? 'ok' : 'error', requests, latency_ms: latency } },
    stages,
    lookups: {
      attempted,
      found,
      empty: answered - found,
      invalid,
      errors,
      follow_ups: Math.min(answered - checked, rng.int(0, 12)),
      trips_checked: checked,
      trips_priced: priced,
      median_answer_ms: latencyStats(samples.slice(2, 2 + answered)).p50,
      stop_reason: stop,
      loop_seconds: round1(seconds),
    },
    deals_found: deals,
    alerts_sent: 0,
    coverage,
    baseline_maturity_pct: maturityPct(coverage),
    notes,
  }
}

function freshnessCounts(trips) {
  const checkedWithin = (hours) => count(trips, (t) => t.checked !== null && NOW_MS - t.checked <= hours * HOUR_MS)
  const ages = trips.filter(hasFare).map((t) => (NOW_MS - t.checked) / HOUR_MS)
  return {
    trips_total: trips.length,
    trips_with_price: ages.length,
    checked_1d: checkedWithin(24),
    checked_3d: checkedWithin(72),
    checked_7d: checkedWithin(168),
    never_checked: count(trips, (t) => t.reason === 'not_checked'),
    last_try_failed: count(trips, (t) => t.failed),
    median_age_hours: baselineStats(ages)?.median ?? null,
  }
}

function telemetryDoc() {
  const runs = STARTS.map(runRecord).reverse()
  const current = runs[runs.length - 1]
  const { status, requests, latency_ms } = current.by_provider.kiwi
  return {
    schema_version: 2,
    mode: 'demo',
    generated_at: current.finished_at,
    health: { status: current.status, reasons: current.reasons },
    schedule: { ...SETTINGS.schedule, last_run_at: current.started_at, last_counting_run_at: null, due_from: null },
    current,
    runs,
    providers: { kiwi: { status, last_ok_at: current.finished_at, last_error: null, requests, latency_ms } },
    lookups: current.lookups,
    freshness: {
      ...freshnessCounts(TRIPS),
      by_slot: Object.fromEntries(SLOTS.map((slot) => [slot.id, freshnessCounts(TRIPS.filter((t) => t.slot === slot))])),
    },
    coverage: current.coverage,
    baseline_maturity_pct: current.baseline_maturity_pct,
  }
}

// ---------------------------------------------------------------- 9. the rules of the data (§5.2, §7.3, §9.4)
function check(condition, message) {
  if (!condition) fail(`rule broken: ${message}`)
}

/** What skywatch.trips.misfit asks of an offer. */
function checkFare(fare, city, slot) {
  const { outbound, inbound } = fare
  const where = `${city.code}:${slot.id}`
  const sameDay = inbound.departs.slice(0, 10) === fare.return_date
  const firstDay = slot.break_id === null || BREAKS.some((b) => b.id === slot.break_id && b.first_day === fare.depart_date)
  const hour = Number(outbound.departs.slice(11, 13))
  check(city.airports.includes(outbound.to) && city.airports.includes(inbound.from), `${where} uses the airports of the city`)
  check(SETTINGS.home_areas.some((a) => a.includes(outbound.from) && a.includes(inbound.to)), `${where} ends in its home area`)
  check(slot.options.some(([d, r]) => d === fare.depart_date && r === fare.return_date), `${where} is on possible dates`)
  check(!firstDay || hour >= firstHour(fare.depart_date, outbound.from), `${where} leaves late enough`)
  check(slot.trip !== 'long_weekend' || sameDay, `${where} flies home on the last day`)
  check(outbound.minutes <= limitOut(slot.trip) && inbound.minutes <= limitBack(slot.trip), `${where} keeps its time limits`)
}

function checkTrip(trip, city) {
  const { key, status, fare, scores, no_data_reason: reason, alternatives } = trip
  const age = trip.checked_at === null ? Infinity : NOW_MS - Date.parse(trip.checked_at)
  const deal = [scores.drop_pct, scores.deal_score, scores.tier, scores.color]
  check(deal.every((value) => (value !== null) === (status === 'VERIFIED')), `${key} has a deal score exactly when VERIFIED`)
  check((scores.provisional_value_score !== null) === (fare !== null), `${key} has a preview score exactly with a fare`)
  check((status === 'NO_DATA') === (fare === null) && (reason === null) === (fare !== null), `${key} has a fare or a reason`)
  check((trip.baseline?.sample_days ?? 0) === trip.sample_days, `${key} counts the days of its baseline`)
  if (fare === null) {
    check(alternatives.length === 0, `${key} has no other dates without a fare`)
    check((reason === 'no_itinerary') === age <= TTL_MS, `${key} was checked in time for its reason`)
    check(reason !== 'not_checked' || age === Infinity, `${key} was never checked`)
    return
  }
  const offers = [fare, ...alternatives]
  check(age <= TTL_MS && fare.observed_at === trip.checked_at, `${key} has a price of its last check`)
  check((trip.sample_days >= REQUIRED_DAYS) === (status === 'VERIFIED'), `${key} is VERIFIED after enough days`)
  check(offers.length <= 5 && new Set(offers.map((o) => o.depart_date)).size === offers.length, `${key} has other departure days`)
  check(offers.every((o, i) => i === 0 || o.price_usd >= offers[i - 1].price_usd), `${key} lists the cheapest dates first`)
  checkFare(fare, city, SLOTS.find((slot) => slot.id === trip.slot))
}

function checkBundles(summary, nationBundles, telemetry) {
  const { stats, globe } = summary
  const cities = nationBundles.flatMap((bundle) => bundle.cities)
  const priced = cities.flatMap((city) => city.trips).filter((trip) => trip.fare !== null)
  for (const city of cities) {
    for (const trip of city.trips) checkTrip(trip, city)
    const best = city.trips.filter((trip) => trip.is_best).map((trip) => trip.key)
    check(best.join() === (city.best?.key ?? ''), `${city.code} has one best trip exactly when it has a price`)
  }
  check(globe.arcs.map((arc) => arc.key).join() === priced.map((trip) => trip.key).join(), 'the globe has one arc per price')
  check(stats.nations_live + stats.nations_warming + stats.nations_no_data === stats.nations_total, 'every nation counts once')
  check(telemetry.lookups.trips_priced === count(priced, (t) => t.checked_at === RUN_START), 'the newest run found its prices')
  for (const { run_id: id, lookups, requests, coverage } of telemetry.runs) {
    const { attempted, found, empty, invalid, errors } = lookups
    check(attempted === found + empty + invalid + errors && Math.min(empty, lookups.follow_ups) >= 0, `${id} counts every search once`)
    check(attempted <= SETTINGS.kiwi.max_requests_per_run && lookups.trips_checked <= attempted, `${id} keeps the search limit`)
    check(requests.total === requests.ok + requests.errors, `${id} counts every request once`)
    check(coverage.live + coverage.warming_up + coverage.no_data === coverage.nations_total, `${id} counts every nation once`)
  }
}

// tests/test_links.py pins the same link.
const LINK_GOLDEN =
  'CBwQAhpLEgoyMDI3LTAzLTExagcIARIDRVdSagcIARIDSkZLagcIARIDUEhMagcIARIDSUFEagcIARIDQldJagcIARIDRENBcgcIARIDS0VG' +
  'GksSCjIwMjctMDMtMjFqBwgBEgNLRUZyBwgBEgNFV1JyBwgBEgNKRktyBwgBEgNQSExyBwgBEgNJQURyBwgBEgNCV0lyBwgBEgNEQ0FAAUgBcAGYAQE'
check(googleFlightsLink(['KEF'], '2027-03-11', '2027-03-21').includes(`?tfs=${LINK_GOLDEN}&`), 'links are as in skywatch.links')

// ---------------------------------------------------------------- 10. write
const summary = summaryBundle()
const nationBundles = NATIONS.map((nation, i) => ({
  schema_version: 2,
  mode: 'demo',
  nation: summary.nations[i],
  cities: nation.cities.map(cityDetail),
}))
const telemetry = telemetryDoc()
checkBundles(summary, nationBundles, telemetry)

/** Writes the file in one step, so that a reader never sees half of it. */
function writeAtomic(path, value, budgetKb) {
  const json = `${JSON.stringify(value)}\n`
  const kb = Buffer.byteLength(json) / 1024
  if (kb > budgetKb) console.warn(`[sample-data] ${path} has ${kb.toFixed(0)} KB, over its budget of ${budgetKb} KB (§9.8)`)
  const temp = `${path}.${process.pid}.tmp`
  writeFileSync(temp, json)
  renameSync(temp, path)
}
const nationsDir = join(OUT, 'nations')
mkdirSync(nationsDir, { recursive: true })
const nationFiles = new Set(NATIONS.map((nation) => `${nation.iso2}.json`))
for (const file of readdirSync(nationsDir)) {
  if (file.endsWith('.json') && !nationFiles.has(file)) rmSync(join(nationsDir, file), { force: true })
}
for (const bundle of nationBundles) writeAtomic(join(nationsDir, `${bundle.nation.iso2}.json`), bundle, 80)
writeAtomic(join(OUT, 'telemetry.json'), telemetry, 250)
writeAtomic(SUMMARY_PATH, summary, 1536)

console.log(
  `[sample-data] demo bundles: ${NATIONS.length} nations, ${CITIES.length} cities, ${TRIPS.length} trips ` +
    `(${COVERAGE.trips_with_fares} priced, ${COVERAGE.trips_verified} verified), ${telemetry.runs.length} runs -> ${OUT}`,
)
