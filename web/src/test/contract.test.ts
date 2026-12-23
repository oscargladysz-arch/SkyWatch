/**
 * Contract checks of the demo bundles that src/test/globalSetup.ts generates (ARCHITECTURE.md §10.10):
 * (1) every object of summary.json, of each nation file and of telemetry.json has exactly the members
 *     of its interface in src/types/bundles.ts, read with the parse rule of §9.7 item 2;
 * (2) the settings mirror of scripts/make-sample-data.mjs matches tests/fixtures/settings.yaml, the settings of
 *     the Python tests. No web test reads the owner's config/settings.yaml, so changing it fails none;
 * (3) the nations and cities are those of config/targets.json, and the generator agrees with skywatch.trips on
 *     2026-12-08, the clock of the test data;
 * (4) every fare fits its trip (§5.2), and its local times and its link are right;
 * (5) the data has every case the other tests look for;
 * (6) every nation has an entry in ISO_NUMERIC, the table of map numbers of the globe.
 */
import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import { describe, expect, it } from 'vitest'
import type { CityDetail, FlightView, OriginInfo, TripDetail, TripType } from '../types/bundles'
import { WEB_ROOT, allTrips, loadNation, loadSummary, loadTelemetry, masterIsoCodes, nationFiles } from './fixtures'

const daysBetween = (first: string, last: string) => (Date.parse(last) - Date.parse(first)) / 86_400_000

// ---------------------------------------------------------------- the parse rule of §9.7 item 2
type TypeNode =
  | { kind: 'union'; options: TypeNode[] }
  | { kind: 'array'; item: TypeNode }
  | { kind: 'record'; value: TypeNode }
  | { kind: 'literal'; value: string | number }
  | { kind: 'name'; name: string }

interface InterfaceDef {
  base: string | null
  members: Map<string, TypeNode>
}

interface Contract {
  aliases: Map<string, TypeNode>
  interfaces: Map<string, InterfaceDef>
}

const OPENERS = '([{<'
const CLOSERS = ')]}>'

function parseType(text: string): TypeNode {
  const tokens = text.match(/"[^"]*"|\d+|[A-Za-z_]\w*|[|[\](),<>]/g) ?? []
  let pos = 0
  const take = (expected?: string): string => {
    const token = tokens[pos++]
    if (token === undefined || (expected !== undefined && token !== expected)) {
      throw new Error(`cannot parse type "${text}" at token ${pos}`)
    }
    return token
  }
  function union(): TypeNode {
    const options = [postfix()]
    while (tokens[pos] === '|') {
      pos++
      options.push(postfix())
    }
    return options.length === 1 ? options[0] : { kind: 'union', options }
  }
  function postfix(): TypeNode {
    let node = primary()
    while (tokens[pos] === '[' && tokens[pos + 1] === ']') {
      pos += 2
      node = { kind: 'array', item: node }
    }
    return node
  }
  function primary(): TypeNode {
    const token = take()
    if (token === '(') {
      const inner = union()
      take(')')
      return inner
    }
    if (token === 'Record') {
      take('<')
      union()
      take(',')
      const value = union()
      take('>')
      return { kind: 'record', value }
    }
    if (token.startsWith('"')) return { kind: 'literal', value: token.slice(1, -1) }
    if (/^\d+$/.test(token)) return { kind: 'literal', value: Number(token) }
    return { kind: 'name', name: token }
  }
  const node = union()
  if (pos !== tokens.length) throw new Error(`cannot parse type "${text}": unexpected "${tokens[pos]}"`)
  return node
}

/** The text between the brace at `open` and its partner, counting (), [], {} and <>. */
function braceBody(text: string, open: number): string {
  let depth = 0
  for (let i = open; i < text.length; i++) {
    if (OPENERS.includes(text[i])) depth++
    else if (CLOSERS.includes(text[i]) && --depth === 0) return text.slice(open + 1, i)
  }
  throw new Error('unbalanced braces in src/types/bundles.ts')
}

/** Members are separated by ";" or by a line break at bracket depth 0; empty pieces are skipped. */
function parseMembers(body: string): Map<string, TypeNode> {
  const pieces: string[] = []
  let depth = 0
  let piece = ''
  for (const char of body) {
    if (OPENERS.includes(char)) depth++
    if (CLOSERS.includes(char)) depth--
    if (depth === 0 && (char === ';' || char === '\n')) {
      pieces.push(piece)
      piece = ''
    } else {
      piece += char
    }
  }
  pieces.push(piece)
  const members = new Map<string, TypeNode>()
  for (const text of pieces.map((p) => p.trim()).filter(Boolean)) {
    const colon = text.indexOf(':')
    members.set(text.slice(0, colon).trim(), parseType(text.slice(colon + 1)))
  }
  return members
}

function parseContract(source: string): Contract {
  const text = source.replace(/\/\*[\s\S]*?\*\//g, '').replace(/\/\/[^\n]*/g, '')
  const aliases = new Map<string, TypeNode>()
  for (const m of text.matchAll(/export type (\w+) = ([^;]+);/g)) aliases.set(m[1], parseType(m[2]))
  const interfaces = new Map<string, InterfaceDef>()
  for (const m of text.matchAll(/export interface (\w+)(?: extends (\w+))? \{/g)) {
    const open = (m.index ?? 0) + m[0].length - 1
    interfaces.set(m[1], { base: m[2] ?? null, members: parseMembers(braceBody(text, open)) })
  }
  return { aliases, interfaces }
}

// ---------------------------------------------------------------- the shape walk
const isObject = (value: unknown): value is Record<string, unknown> =>
  typeof value === 'object' && value !== null && !Array.isArray(value)

function membersOf(contract: Contract, name: string): Map<string, TypeNode> {
  const def = contract.interfaces.get(name)
  if (!def) throw new Error(`unknown interface ${name}`)
  return new Map([...(def.base ? membersOf(contract, def.base) : []), ...def.members])
}

/** Appends to `errors` one line per place where `value` does not have the type `node`. */
function checkValue(contract: Contract, value: unknown, node: TypeNode, path: string, errors: string[]): void {
  switch (node.kind) {
    case 'union': {
      if (node.options.every((option) => option.kind === 'literal')) {
        const allowed = node.options.map((option) => (option.kind === 'literal' ? option.value : null))
        if (!allowed.includes(value as string | number)) errors.push(`${path}: ${JSON.stringify(value)} is not one of ${JSON.stringify(allowed)}`)
        return
      }
      // A value that is not null is reported against the other members of `T | null`.
      const options = node.options.filter((option) => value === null || !(option.kind === 'name' && option.name === 'null'))
      const attempts = options.map((option) => {
        const found: string[] = []
        checkValue(contract, value, option, path, found)
        return found
      })
      if (attempts.some((found) => found.length === 0)) return
      errors.push(...attempts.reduce((best, found) => (found.length < best.length ? found : best)))
      return
    }
    case 'array':
      if (!Array.isArray(value)) errors.push(`${path}: expected an array`)
      else value.forEach((item, i) => checkValue(contract, item, node.item, `${path}[${i}]`, errors))
      return
    case 'record':
      if (!isObject(value)) errors.push(`${path}: expected an object`)
      else for (const [key, item] of Object.entries(value)) checkValue(contract, item, node.value, `${path}.${key}`, errors)
      return
    case 'literal':
      if (value !== node.value) errors.push(`${path}: expected ${JSON.stringify(node.value)}, got ${JSON.stringify(value)}`)
      return
    case 'name':
      checkNamed(contract, value, node.name, path, errors)
  }
}

function checkNamed(contract: Contract, value: unknown, name: string, path: string, errors: string[]): void {
  if (name === 'string' || name === 'boolean') {
    if (typeof value !== name) errors.push(`${path}: expected a ${name}, got ${JSON.stringify(value)}`)
    return
  }
  if (name === 'number') {
    if (typeof value !== 'number' || !Number.isFinite(value)) errors.push(`${path}: expected a number, got ${JSON.stringify(value)}`)
    return
  }
  if (name === 'null') {
    if (value !== null) errors.push(`${path}: expected null`)
    return
  }
  const alias = contract.aliases.get(name)
  if (alias) {
    checkValue(contract, value, alias, path, errors)
    return
  }
  const members = membersOf(contract, name)
  if (!isObject(value)) {
    errors.push(`${path}: expected a ${name} object`)
    return
  }
  for (const key of Object.keys(value)) if (!members.has(key)) errors.push(`${path}: ${name} has no member ${key}`)
  for (const [key, type] of members) {
    if (key in value) checkValue(contract, value[key], type, `${path}.${key}`, errors)
    else errors.push(`${path}: missing member ${key} of ${name}`)
  }
}

const contract = parseContract(readFileSync(join(WEB_ROOT, 'src', 'types', 'bundles.ts'), 'utf8'))

function shapeErrors(value: unknown, root: string, path: string): string[] {
  const errors: string[] = []
  checkNamed(contract, value, root, path, errors)
  return errors
}

describe('bundle shapes (src/types/bundles.ts, §9.7 item 2)', () => {
  it('reads one-line and multi-line interfaces, extends clauses and open maps', () => {
    expect([...membersOf(contract, 'LatLon').keys()]).toEqual(['lat', 'lon'])
    expect(contract.interfaces.get('GlobeArc')?.base).toBe('TripRef')
    expect(membersOf(contract, 'GlobeArc').has('scores')).toBe(true)
    expect(contract.interfaces.get('RunRecord')?.members.get('stages')?.kind).toBe('record')
    expect(contract.aliases.get('Mode')).toEqual({
      kind: 'union',
      options: ['live', 'mock', 'demo'].map((value) => ({ kind: 'literal', value })),
    })
  })

  it('summary.json has exactly the members of SummaryBundle at every level', () => {
    expect(shapeErrors(loadSummary(), 'SummaryBundle', 'summary').slice(0, 20)).toEqual([])
  })

  it('every nation file has exactly the members of NationBundle at every level', () => {
    const errors = nationFiles().flatMap((file) => shapeErrors(loadNation(file), 'NationBundle', file))
    expect(errors.slice(0, 20)).toEqual([])
  })

  it('telemetry.json has exactly the members of TelemetryDoc at every level', () => {
    expect(shapeErrors(loadTelemetry(), 'TelemetryDoc', 'telemetry').slice(0, 20)).toEqual([])
  })

  it('finds an extra member, a missing member and a wrong value', () => {
    const summary = loadSummary()
    const broken = {
      ...summary,
      schema_version: 1,
      stats: { ...summary.stats, origin: 'JFK' },
      calendar: { ...summary.calendar, note: undefined },
    }
    expect(shapeErrors(JSON.parse(JSON.stringify(broken)), 'SummaryBundle', 'summary')).toEqual([
      'summary.schema_version: expected 2, got 1',
      'summary.calendar: missing member note of CalendarBlock',
      'summary.stats: GlobalStats has no member origin',
    ])
  })
})

// ---------------------------------------------------------------- the settings mirror
const yamlText = readFileSync(join(WEB_ROOT, '..', 'tests', 'fixtures', 'settings.yaml'), 'utf8')
const yamlLines = yamlText.split('\n')
const escapeRegExp = (text: string) => text.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
const scalar = (value: string | number | boolean | null) => `["']?${escapeRegExp(String(value))}["']?`

/** A line `key: value` (quotes and a trailing comment allowed). */
const keyLine = (key: string, value: string | number | boolean | null) =>
  new RegExp(`^\\s*${key}:\\s*${scalar(value)}\\s*(#.*)?$`, 'm')

/** The line that matches `pattern` and the lines indented below it: one YAML entry, flow or block style. */
function yamlEntry(pattern: RegExp): string {
  const start = yamlLines.findIndex((line) => pattern.test(line))
  if (start < 0) return ''
  const indent = yamlLines[start].search(/\S/)
  const end = yamlLines.findIndex((line, i) => i > start && line.trim() !== '' && line.search(/\S/) <= indent)
  return yamlLines.slice(start, end < 0 ? undefined : end).join('\n')
}

/** `key: value` inside one entry, ended by a comma, a brace, a comment or the end of the line. */
const entryValue = (key: string, value: string | number | boolean | null) =>
  new RegExp(`\\b${key}:\\s*${scalar(value)}\\s*(,|}|#|$)`, 'm')

function yamlNumber(key: string): number {
  const match = new RegExp(`^\\s*${key}:\\s*(\\d+)\\s*(#.*)?$`, 'm').exec(yamlText)
  if (!match) throw new Error(`tests/fixtures/settings.yaml has no number ${key}`)
  return Number(match[1])
}

/** The value of a line `key: [ABC, ...]` or `key: {ABC: 1, ...}`: codes, lists of codes, or numbers by code. */
const yamlCodes = (key: string): unknown =>
  JSON.parse((new RegExp(`^\\s*${key}:\\s*([[{].*[\\]}])`, 'm').exec(yamlText)?.[1] ?? 'null').replace(/[A-Z]{3}/g, '"$&"'))

describe('settings mirror (tests/fixtures/settings.yaml)', () => {
  const { settings, origins, calendar } = loadSummary()
  const { schedule, runs } = loadTelemetry()

  it('has the home airports, hours, schedule, horizon, search limit, TTL, baseline days and scoring values of the settings', () => {
    expect(settings.origins).toEqual(yamlCodes('origins'))
    expect(settings.home_areas).toEqual(yamlCodes('home_areas'))
    expect(yamlText).toMatch(keyLine('cron', settings.cron))
    expect(yamlText).toMatch(keyLine('cadence_hours', settings.cadence_hours))
    expect(yamlText).toMatch(keyLine('tolerance_minutes', schedule.tolerance_minutes))
    expect(yamlText).toMatch(keyLine('horizon_days', settings.horizon_days))
    expect(yamlText).toMatch(keyLine('first_day_from_hour', settings.first_day_from_hour))
    const ownHours = origins.filter((o) => o.class_day_from_hour !== null).map((o) => [o.iata, o.class_day_from_hour])
    expect(Object.fromEntries(ownHours)).toEqual(yamlCodes('class_day_from_hour'))
    expect(yamlText).toMatch(keyLine('max_requests_per_run', settings.searches_per_scrape))
    expect(yamlText).toMatch(keyLine('fare_ttl_hours', settings.fare_ttl_hours))
    expect(yamlText).toMatch(keyLine('min_baseline_days', settings.min_baseline_days))
    expect(yamlText).toMatch(keyLine('clamp_pct', settings.clamp_pct))
    expect(yamlText).toMatch(keyLine('min_drop_pct', settings.alert_min_drop_pct))
  })

  it('has the lead days, dashboard URL, run limit and self-transfer cities of the settings', () => {
    expect(yamlText).toMatch(keyLine('min_lead_days', daysBetween(calendar.today, calendar.first_depart)))
    expect(yamlText).toMatch(keyLine('url', settings.dashboard_url))
    expect(yamlText).toMatch(keyLine('max_runs', runs.length))
    const marked = [...allTrips()].filter(({ trip }) => trip.self_transfer).map(({ city }) => city.code)
    expect(new Set(marked)).toEqual(new Set(yamlCodes('self_transfer') as string[]))
  })

  it('has runs that keep the limits of the settings', () => {
    const wrong = runs.filter(
      ({ lookups, requests }) =>
        lookups.attempted > yamlNumber('max_requests_per_run') ||
        lookups.loop_seconds > yamlNumber('time_budget_seconds') ||
        lookups.loop_seconds < (requests.total - 1) * yamlNumber('min_gap_seconds') ||
        (lookups.stop_reason === 'error_streak' && lookups.errors < yamlNumber('max_error_streak')),
    )
    expect(wrong.map((run) => run.run_id)).toEqual([])
  })

  it('has the calendar name, note, terms, breaks and blackouts of the settings', () => {
    expect(yamlText).toMatch(keyLine('name', calendar.name))
    expect(yamlText).toMatch(keyLine('note', calendar.note))
    const windows = [...calendar.terms, ...calendar.breaks, ...calendar.blackouts]
    const yamlIds = [...yamlText.matchAll(/^\s*-\s*\{?\s*id:\s*([a-z0-9-]+)/gm)].map((match) => match[1])
    expect(windows.map((window) => window.id).sort()).toEqual(yamlIds.sort())
    const mismatches = windows.flatMap((window) => {
      const entry = yamlEntry(new RegExp(`\\bid:\\s*${scalar(window.id)}\\s*(,|#|$)`))
      return (['name', 'first_day', 'last_day'] as const)
        .filter((key) => !entryValue(key, window[key]).test(entry))
        .map((key) => `${window.id}.${key}`)
    })
    expect(mismatches).toEqual([])
  })

  it('has the trip rules and travel-time limits of the settings', () => {
    const mismatches = calendar.trip_types.flatMap((type) => {
      const entry = yamlEntry(new RegExp(`^\\s*${type.trip}:`))
      const lengthRules: [string, RegExp][] =
        type.depart_weekday === null
          ? [
              ['days_min', entryValue('days_min', type.days_min)],
              ['days_max', entryValue('days_max', type.days_max)],
            ]
          : [
              ['depart_weekday', entryValue('depart_weekday', type.depart_weekday)],
              ['nights', entryValue('nights', type.days_min - 1)],
            ]
      const rules: [string, RegExp][] = [
        ['enabled', entryValue('enabled', type.enabled)],
        ['max_travel_minutes', entryValue('max_travel_minutes', type.max_travel_minutes)],
        ...lengthRules,
      ]
      return rules.filter(([, pattern]) => !pattern.test(entry)).map(([key]) => `${type.trip}.${key}`)
    })
    expect(mismatches).toEqual([])
  })

  it('adds the return slack of the trip type, or else the general one, to every travel-time limit', () => {
    const general = yamlNumber('return_slack_minutes')
    const slackOf = (trip: TripType) =>
      Number(/\breturn_slack_minutes:\s*(\d+)/.exec(yamlEntry(new RegExp(`^\\s*${trip}:`)))?.[1] ?? general)
    expect(calendar.trip_types.map((type) => type.return_max_travel_minutes)).toEqual(
      calendar.trip_types.map((type) => (type.max_travel_minutes === null ? null : type.max_travel_minutes + slackOf(type.trip))),
    )
  })
})

// ---------------------------------------------------------------- the catalog
/** An origin of the catalog has these members of an OriginInfo, a city these of a CityDetail; both have a time zone. */
const ORIGIN_FACTS = ['iata', 'name', 'short_name', 'metro', 'lat', 'lon'] as const
type OriginFacts = Pick<OriginInfo, (typeof ORIGIN_FACTS)[number]>
const CITY_FACTS = ['code', 'name', 'lat', 'lon', 'airports', 'is_gateway', 'gateway_note', 'located_in_iso2'] as const
type CityFacts = Pick<CityDetail, (typeof CITY_FACTS)[number]>
interface Catalog {
  origins: (OriginFacts & { tz: string })[]
  nations: { iso2: string; name: string; region: string; continent: string; cities: (CityFacts & { tz: string })[] }[]
}
const catalog = JSON.parse(readFileSync(join(WEB_ROOT, '..', 'config', 'targets.json'), 'utf8')) as Catalog

describe('catalog (config/targets.json)', () => {
  const summary = loadSummary()

  it('has every nation in master order, and one file for each', () => {
    expect(summary.nations.map((n) => n.iso2)).toEqual(masterIsoCodes())
    expect(nationFiles()).toEqual(masterIsoCodes().map((iso2) => `${iso2}.json`).sort())
    for (const { iso2, name, region, continent, cities } of catalog.nations) {
      const row = summary.nations.find((n) => n.iso2 === iso2)
      expect(row).toMatchObject({ name, region, continent, cities: cities.map((city) => city.code) })
      expect(loadNation(`${iso2}.json`).nation).toEqual(row)
    }
  })

  it('has every city with its airports and the six home airports', () => {
    const cities = summary.nations.flatMap(({ iso2 }) => loadNation(`${iso2}.json`).cities)
    const facts = (city: CityFacts) => CITY_FACTS.map((key) => city[key])
    expect(cities.map(facts)).toEqual(catalog.nations.flatMap((nation) => nation.cities).map(facts))
    const originFacts = (origin: OriginFacts) => ORIGIN_FACTS.map((key) => origin[key])
    expect(summary.origins.map(originFacts)).toEqual(catalog.origins.map(originFacts))
  })
})

// ---------------------------------------------------------------- cross-check with skywatch.trips on 2026-12-08
describe('cross-check with skywatch.trips on 2026-12-08', () => {
  const summary = loadSummary()

  it('runs on the clock of the test data', () => {
    expect(summary.calendar.today).toBe('2026-12-08')
  })

  it('counts the eligible cities of each trip type and the trips', () => {
    const eligible = (type: TripType) => summary.globe.points.filter((p) => p.eligible.includes(type)).length
    expect([eligible('long_weekend'), eligible('break_8'), eligible('break_11')]).toEqual([15, 55, 119])
    expect(summary.stats.trips_total).toBe(363)
  })

  it('has the active slots with their options', () => {
    expect(summary.calendar.slots.map((s) => [s.id, s.options])).toEqual([
      ['long_weekend', 47],
      ['break_8@spring-2027', 9],
      ['break_11@spring-2027', 1],
      ['break_8@postgrad-2027', 159],
      ['break_11@postgrad-2027', 506],
    ])
    const longWeekend = summary.calendar.slots[0]
    expect([longWeekend.first_depart, longWeekend.last_return]).toEqual(['2026-12-24', '2027-12-05'])
  })

  it('puts home at the mean point of the six origins', () => {
    expect(summary.home).toEqual({ lat: 39.6978, lon: -75.7267 })
  })
})

// ---------------------------------------------------------------- the fares
const dayOf = (localTime: string) => localTime.slice(0, 10)
/** The date of the landing minus the date of the take-off. */
const dayOffset = ({ departs, arrives }: FlightView) => daysBetween(dayOf(departs), dayOf(arrives))

/** The moment at which the clocks of a time zone show `localTime`. */
function momentOf(localTime: string, timeZone: string): number {
  const shown = Date.parse(`${localTime}Z`)
  const clock = new Intl.DateTimeFormat('sv-SE', { timeZone, dateStyle: 'short', timeStyle: 'short' })
  const offset = (ms: number) => Date.parse(`${clock.format(ms).replace(' ', 'T')}Z`) - ms
  // The second step matters on the days the clocks change.
  return shown - offset(shown - offset(shown))
}

describe('fares of the sample data', () => {
  const { settings, origins, calendar } = loadSummary()
  const priced = [...allTrips()].flatMap(({ city, trip }) => (trip.fare ? [{ city, trip, fare: trip.fare }] : []))
  const cityZone = new Map(catalog.nations.flatMap((nation) => nation.cities).map((city) => [city.code, city.tz]))
  const homeZone = new Map<string, string>(catalog.origins.map((origin) => [origin.iata, origin.tz]))

  it('land at the local time that the travel time gives', () => {
    const wrong = priced.filter(({ city, fare: { outbound, inbound } }) => {
      const abroad = cityZone.get(city.code) ?? ''
      const flights: [FlightView, string, string][] = [
        [outbound, homeZone.get(outbound.from) ?? '', abroad],
        [inbound, abroad, homeZone.get(inbound.to) ?? ''],
      ]
      return flights.some(([f, from, to]) => momentOf(f.arrives, to) - momentOf(f.departs, from) !== f.minutes * 60_000)
    })
    expect(wrong.map(({ trip }) => trip.key)).toEqual([])
  })

  it('keep the rules of their trip', () => {
    const problems = priced.flatMap(({ city, trip, fare }) => {
      const { outbound, inbound, depart_date: depart, return_date: back } = fare
      const slot = calendar.slots.find((s) => s.id === trip.slot)
      const type = calendar.trip_types.find((t) => t.trip === trip.trip)
      const window = calendar.breaks.find((b) => b.id === trip.break_id)
      if (!slot || !type) return [`${trip.key}: no slot or trip type`]
      const inTerm = calendar.terms.some((t) => t.first_day <= depart && depart <= t.last_day)
      const inBreak = calendar.breaks.some((b) => b.first_day < depart && depart <= b.last_day)
      const ownHour = origins.find((o) => o.iata === outbound.from)?.class_day_from_hour
      const firstHour = inTerm && !inBreak ? (ownHour ?? settings.first_day_from_hour) : settings.first_day_from_hour
      const rules = {
        'airports of the city': city.airports.includes(outbound.to) && city.airports.includes(inbound.from),
        'one home area': settings.home_areas.some((area: string[]) => area.includes(outbound.from) && area.includes(inbound.to)),
        'days from home to home': dayOf(outbound.departs) === depart && dayOf(inbound.arrives) === back,
        'number of days': fare.days === daysBetween(depart, back) + 1 && fare.days >= type.days_min && fare.days <= type.days_max,
        'dates of the slot': slot.first_depart <= depart && back <= slot.last_return,
        'inside the break': !window || (window.first_day <= depart && back <= window.last_day),
        'no blackout': !calendar.blackouts.some((b) => b.first_day <= back && depart <= b.last_day),
        'first hour of the first day': (window && depart !== window.first_day) || Number(outbound.departs.slice(11, 13)) >= firstHour,
        'home on the last day of a long weekend': trip.trip !== 'long_weekend' || dayOf(inbound.departs) === back,
        'limit of the way out': outbound.minutes <= (type.max_travel_minutes ?? Infinity),
        'limit of the way back': inbound.minutes <= (type.return_max_travel_minutes ?? Infinity),
        'demo source': fare.source === 'demo' && [fare, ...trip.alternatives].every((option) => option.booking_link === null),
      }
      return Object.entries(rules).flatMap(([rule, kept]) => (kept ? [] : [`${trip.key}: ${rule}`]))
    })
    expect(problems).toEqual([])
  })

  it('come with the cheapest offers of up to four other departure days', () => {
    const wrong = priced.filter(({ trip, fare }) => {
      const offers = [fare, ...trip.alternatives]
      const prices = offers.map((offer) => offer.price_usd)
      const days = new Set(offers.map((offer) => offer.depart_date))
      return offers.length > 5 || days.size !== offers.length || prices.some((price, i) => i > 0 && price < prices[i - 1])
    })
    expect(wrong.map(({ trip }) => trip.key)).toEqual([])
  })

  it('link to Google Flights with the take-off days of both flights and all airports', () => {
    const wrong = priced.filter(({ city, fare }) => {
      const link = new URL(fare.google_flights_link)
      const query = Buffer.from(link.searchParams.get('tfs') ?? '', 'base64url').toString('latin1')
      const days = [fare.depart_date, dayOf(fare.inbound.departs)]
      const airports = [...settings.origins, ...city.airports, ...city.airports, ...settings.origins]
      return (
        link.origin + link.pathname !== 'https://www.google.com/travel/flights' ||
        query.match(/\d{4}-\d{2}-\d{2}/g)?.join() !== days.join() ||
        query.match(/[A-Z]{3}/g)?.join() !== airports.join()
      )
    })
    expect(wrong.map(({ trip }) => trip.key)).toEqual([])
  })
})

// ---------------------------------------------------------------- the cases the other tests look for
describe('cases of the sample data', () => {
  const missing = <T,>(items: T[], cases: Record<string, (item: T) => boolean>) =>
    Object.entries(cases).flatMap(([name, matches]) => (items.some(matches) ? [] : [name]))
  const trips = [...allTrips()].map(({ trip }) => trip)

  it('has a trip for every status, tier, reason and kind of history', () => {
    const tiers = ['STEAL', 'GREAT_DEAL', 'GOOD_DEAL', 'TYPICAL', 'ABOVE_AVG', 'OVERPRICED']
    const onClassDay = (t: TripDetail) => t.fare?.depart_date === '2027-03-04'
    expect(
      missing(trips, {
        ...Object.fromEntries(tiers.map((tier) => [tier, (t: TripDetail) => t.scores.tier === tier])),
        'nothing that fits': (t) => t.no_data_reason === 'no_itinerary' && !t.self_transfer,
        'nothing that fits with a self-transfer': (t) => t.no_data_reason === 'no_itinerary' && t.self_transfer,
        'failed check after an answer': (t) => t.no_data_reason === 'lookup_failed' && t.checked_at !== null,
        'failed check without an answer': (t) => t.no_data_reason === 'lookup_failed' && t.checked_at === null,
        'price too old': (t) => t.no_data_reason === 'stale',
        'not checked yet': (t) => t.no_data_reason === 'not_checked',
        'no price, but a history': (t) => t.fare === null && t.baseline !== null && t.sparkline !== null,
        'no price and no history': (t) => t.fare === null && t.baseline === null && t.sparkline === null,
        'price without a day before': (t) => t.status === 'WARMING_UP' && t.sample_days === 0,
        'price with one day before': (t) => t.status === 'WARMING_UP' && t.sample_days === 1,
        'VERIFIED best trip of a city': (t) => t.is_best && t.status === 'VERIFIED',
        'WARMING_UP best trip of a city': (t) => t.is_best && t.status === 'WARMING_UP',
        'price and no other dates': (t) => t.fare !== null && t.alternatives.length === 0,
        'price and four other dates': (t) => t.alternatives.length === 4,
        'VERIFIED long weekend with other dates': (t) => t.trip === 'long_weekend' && t.status === 'VERIFIED' && t.alternatives.length > 0,
        'price that leaves Washington after the last class': (t) => onClassDay(t) && ['IAD', 'BWI', 'DCA'].includes(t.fare?.outbound.from ?? ''),
        'price that leaves New York or Philadelphia during class': (t) =>
          onClassDay(t) && ['EWR', 'JFK', 'PHL'].includes(t.fare?.outbound.from ?? '') && Number(t.fare?.outbound.departs.slice(11, 13)) < 14,
      }),
    ).toEqual([])
  })

  it('has a fare for every kind of flight and bags', () => {
    const fares = trips.flatMap((trip) => (trip.fare ? [{ ...trip.fare, self_transfer: trip.self_transfer }] : []))
    type Fare = (typeof fares)[number]
    const flights = fares.flatMap((fare) => [fare.outbound, fare.inbound])
    const bags = (personal: number, cabin: number, checked: number) => (fare: Fare) =>
      fare.bags?.personal_item === personal && fare.bags.cabin_bag === cabin && fare.bags.checked_bag === checked
    expect(
      missing(fares, {
        'unknown bags': (fare) => fare.bags === null,
        'no bags': bags(0, 0, 0),
        'personal item': bags(1, 0, 0),
        'cabin bag': bags(1, 1, 0),
        'checked bag': bags(1, 1, 1),
        'two checked bags': bags(1, 1, 2),
        'self-transfer allowed': (fare) => fare.self_transfer,
        'flight out that lands a day later': (fare) => dayOffset(fare.outbound) === 1,
        'flight out that lands two days later': (fare) => dayOffset(fare.outbound) === 2,
        'flight home that takes off the day before it lands': (fare) => dayOffset(fare.inbound) === 1,
        'flight home that lands the day before it takes off': (fare) => dayOffset(fare.inbound) === -1,
      }),
    ).toEqual([])
    expect(
      missing(flights, {
        nonstop: (flight) => flight.stops.length === 0,
        'one stop': (flight) => flight.stops.length === 1,
        'two stops': (flight) => flight.stops.length === 2,
        'change of airports': (flight) => flight.stops.some((stop) => stop.includes('/')),
        'two airlines': (flight) => flight.airlines.length === 2,
        'unknown airline': (flight) => flight.airlines.length === 0,
        'same day': (flight) => dayOffset(flight) === 0,
      }),
    ).toEqual([])
  })

  it('has a stop on every flight beyond 12,000 km', () => {
    const far = [...allTrips()].flatMap(({ city, trip }) => (city.distance_km > 12_000 && trip.fare ? [{ key: trip.key, ...trip.fare }] : []))
    expect(far.length).toBeGreaterThan(0)
    expect(far.filter((fare) => [fare.outbound, fare.inbound].some((flight) => flight.stops.length === 0)).map((fare) => fare.key)).toEqual([])
  })

  it('has nations with and without a price, and Reykjavik with a price for every trip', () => {
    const { nations, globe } = loadSummary()
    const inReach = (iso2: string) => globe.points.some((p) => p.iso2 === iso2 && p.eligible.includes('long_weekend'))
    expect(
      missing(nations, {
        LIVE: (nation) => nation.coverage === 'LIVE',
        WARMING_UP: (nation) => nation.coverage === 'WARMING_UP',
        NO_DATA: (nation) => nation.coverage === 'NO_DATA',
        'no price for a long weekend in reach': (n) => n.cheapest !== null && n.by_trip.long_weekend === null && inReach(n.iso2),
      }),
    ).toEqual([])
    const reykjavik = loadNation('IS.json').cities[0]
    expect(reykjavik.eligible).toHaveLength(3)
    expect(reykjavik.trips.filter((trip) => trip.fare === null).map((trip) => trip.key)).toEqual([])
  })

  it('has a healthy newest run without notes, and older runs that were blocked, failed or ran into errors', () => {
    const { current, runs, providers } = loadTelemetry()
    expect([current.status, current.reasons, current.notes, providers.kiwi.status]).toEqual(['HEALTHY', [], [], 'ok'])
    expect(
      missing(runs, {
        blocked: (run) => run.by_provider.kiwi.status === 'blocked' && run.lookups.stop_reason === 'http_block',
        'errors in a row': (run) => run.by_provider.kiwi.status === 'error' && run.lookups.stop_reason === 'error_streak',
        'internal error': (run) => run.status === 'ERROR',
        'notes and reasons': (run) => run.notes.length > 0 && run.reasons.length > 0,
      }),
    ).toEqual([])
  })
})

// ---------------------------------------------------------------- the globe
describe('globe shapes', () => {
  it('every nation of the summary has an ISO_NUMERIC entry', async () => {
    const { ISO_NUMERIC } = await import('../features/globe/geo')
    expect(loadSummary().nations.map((n) => n.iso2).filter((iso2) => !(iso2 in ISO_NUMERIC))).toEqual([])
  })
})
