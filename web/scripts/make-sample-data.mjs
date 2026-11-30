#!/usr/bin/env node
/**
 * SkyWatch dev sample data.
 *
 * Writes schema-conformant bundles (ARCHITECTURE.md §9, mode "demo") into web/public/data/
 * ONLY when web/public/data/summary.json does not exist yet, so it never overwrites real
 * exporter output. The Python `--seed-demo` / live exporter (skywatch.export) replaces it.
 *
 * Catalog: config/targets.json (the real registry, §4) when present; otherwise a built-in
 * one-city-per-nation fallback built from config/nations_master.json + config/origins.json.
 * Scoring mirrors §7: warmup gate (7 prior days), drop/deal_score/tier/color, provisional
 * value score (§7.5) and the "best" / aggregation rules (§7.6).
 *
 * Usage: node scripts/make-sample-data.mjs [--force] [--now 2026-11-29T18:02:07Z] [--seed 42] [--out DIR]
 *   --force  regenerate even if summary.json exists (refuses when it is mode "live").
 */
import { existsSync, mkdirSync, readFileSync, readdirSync, rmSync, writeFileSync } from 'node:fs'
import { dirname, join, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

const HERE = dirname(fileURLToPath(import.meta.url))
const WEB = resolve(HERE, '..')
const ROOT = resolve(WEB, '..')
const CONFIG = join(ROOT, 'config')

// ---------------------------------------------------------------- args
const args = process.argv.slice(2)
const argValue = (name) => {
  const i = args.indexOf(name)
  return i >= 0 ? args[i + 1] : undefined
}
const FORCE = args.includes('--force')
const OUT = resolve(argValue('--out') ?? join(WEB, 'public', 'data'))
const SEED = Number(argValue('--seed') ?? 20261129)

const summaryPath = join(OUT, 'summary.json')
if (existsSync(summaryPath)) {
  let mode = 'unknown'
  try {
    mode = JSON.parse(readFileSync(summaryPath, 'utf8')).mode
  } catch {
    /* unreadable: treat as unknown */
  }
  if (!FORCE) {
    console.log(`[sample-data] ${summaryPath} exists (mode "${mode}"); leaving exporter output untouched.`)
    process.exit(0)
  }
  if (mode === 'live') {
    console.error('[sample-data] refusing --force: existing bundles are LIVE exporter output.')
    process.exit(1)
  }
}

// ---------------------------------------------------------------- settings (mirror config/settings.yaml defaults)
const SETTINGS = {
  origins: ['EWR', 'JFK', 'PHL', 'IAD', 'BWI', 'DCA'],
  nights_min: 3,
  nights_max: 5,
  flex_enabled: true,
  flex_nights_min: 6,
  flex_nights_max: 7,
  min_baseline_days: 7,
  alert_min_drop_pct: 20,
  clamp_pct: 40,
  cadence_hours: 6,
  cron: '0 */6 * * *',
  dashboard_url: null,
}
const SPARKLINE_DAYS = 60
const MAX_RUNS = 60
const SERP = { monthly_cap: 180, provider_monthly_limit: 250, daily_cap: 6 }

// ---------------------------------------------------------------- deterministic RNG
function mulberry32(a) {
  return function rand() {
    a |= 0
    a = (a + 0x6d2b79f5) | 0
    let t = Math.imul(a ^ (a >>> 15), 1 | a)
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296
  }
}
const rand = mulberry32(SEED)
const between = (lo, hi) => lo + (hi - lo) * rand()
const intBetween = (lo, hi) => Math.floor(between(lo, hi + 1))
const chance = (p) => rand() < p
const pick = (arr) => arr[Math.floor(rand() * arr.length)]
function gauss() {
  const u = Math.max(rand(), 1e-9)
  const v = rand()
  return Math.sqrt(-2 * Math.log(u)) * Math.cos(2 * Math.PI * v)
}
function hashStr(s) {
  let h = 2166136261
  for (let i = 0; i < s.length; i++) h = Math.imul(h ^ s.charCodeAt(i), 16777619)
  return (h >>> 0) / 4294967296
}

// ---------------------------------------------------------------- math twins of the Python engine
function round1(x) {
  const scaled = x * 10
  const fl = Math.floor(scaled)
  const diff = scaled - fl
  const r = diff > 0.5 ? fl + 1 : diff < 0.5 ? fl : fl % 2 === 0 ? fl : fl + 1
  return r / 10
}
const GRADIENT_STOPS = [
  [0.0, '#EF4444'], [12.5, '#EF4444'], [34.375, '#FB923C'], [50.0, '#FBBF24'],
  [62.5, '#A3E635'], [78.125, '#4ADE80'], [93.75, '#00E676'], [100.0, '#00E676'],
]
function scoreColor(score) {
  const s = Math.min(100, Math.max(0, score))
  const rgb = (h) => [1, 3, 5].map((i) => parseInt(h.slice(i, i + 2), 16))
  for (let i = 0; i < GRADIENT_STOPS.length - 1; i++) {
    const [s0, c0] = GRADIENT_STOPS[i]
    const [s1, c1] = GRADIENT_STOPS[i + 1]
    if (s <= s1) {
      const t = s1 === s0 ? 0 : (s - s0) / (s1 - s0)
      const a = rgb(c0)
      const b = rgb(c1)
      return '#' + a.map((v, k) => Math.floor(v + (b[k] - v) * t + 0.5).toString(16).toUpperCase().padStart(2, '0')).join('')
    }
  }
  return '#00E676'
}
const dealScore = (drop) => round1(Math.min(100, Math.max(0, 50 + (drop * 50) / SETTINGS.clamp_pct)))
function classifyTier(d) {
  if (d >= 30) return 'STEAL'
  if (d >= 15) return 'GREAT_DEAL'
  if (d >= 5) return 'GOOD_DEAL'
  if (d > -5) return 'TYPICAL'
  if (d > -20) return 'ABOVE_AVG'
  return 'OVERPRICED'
}
const DEAL_TIERS = new Set(['STEAL', 'GREAT_DEAL', 'GOOD_DEAL'])
function haversineKm(lat1, lon1, lat2, lon2) {
  const R = 6371.0088
  const rad = Math.PI / 180
  const p1 = lat1 * rad
  const p2 = lat2 * rad
  const dp = p2 - p1
  const dl = (lon2 - lon1) * rad
  const a = Math.sin(dp / 2) ** 2 + Math.cos(p1) * Math.cos(p2) * Math.sin(dl / 2) ** 2
  return 2 * R * Math.asin(Math.min(1, Math.sqrt(a)))
}
function median(values) {
  const v = [...values].sort((a, b) => a - b)
  const n = v.length
  return n % 2 ? v[(n - 1) / 2] : (v[n / 2 - 1] + v[n / 2]) / 2
}
/** statistics.quantiles(v, n=4, method="inclusive")[0]; the value itself when n == 1. */
function p25(values) {
  const v = [...values].sort((a, b) => a - b)
  if (v.length === 1) return v[0]
  const m = (v.length - 1) * 0.25
  const j = Math.floor(m)
  const delta = m - j
  return j + 1 < v.length ? v[j] * (1 - delta) + v[j + 1] * delta : v[j]
}

// ---------------------------------------------------------------- time helpers (UTC)
const DAY_MS = 86_400_000
const DOW = ['SUN', 'MON', 'TUE', 'WED', 'THU', 'FRI', 'SAT']
const isoUtc = (ms) => new Date(ms).toISOString().replace(/\.\d{3}Z$/, 'Z')
const dayStr = (ms) => new Date(ms).toISOString().slice(0, 10)
const dayMs = (day) => Date.parse(`${day}T00:00:00Z`)
const addDays = (day, n) => dayStr(dayMs(day) + n * DAY_MS)
const weekday = (day) => DOW[new Date(dayMs(day)).getUTCDay()]

const nowArg = argValue('--now')
const CAD_MS = SETTINGS.cadence_hours * 3_600_000
const RUN_START_MS = nowArg
  ? Date.parse(nowArg)
  : Math.floor((Date.now() - 10 * 60_000) / CAD_MS) * CAD_MS + 127_000 // cron slot + 2m07s queue delay
const TODAY = dayStr(RUN_START_MS)

// ---------------------------------------------------------------- catalog
const readJson = (p) => JSON.parse(readFileSync(p, 'utf8'))
const master = readJson(join(CONFIG, 'nations_master.json'))
const originsDoc = readJson(join(CONFIG, 'origins.json'))
const ORIGINS = SETTINGS.origins.map((code) => {
  const o = originsDoc.origins.find((x) => x.iata === code)
  if (!o) throw new Error(`origin ${code} missing from origins.json`)
  return o
})

let airlineNames = {}
const airlinesPath = join(CONFIG, 'airlines.json')
if (existsSync(airlinesPath)) airlineNames = readJson(airlinesPath).airlines ?? {}

/** Built-in fallback: one primary city per nation (code, name, lat, lon, airport). */
const FALLBACK_CITIES = {
  AR: ['BUE', 'Buenos Aires', -34.61, -58.37, 'EZE'], BO: ['LPB', 'La Paz', -16.5, -68.15, 'LPB'],
  BR: ['SAO', 'Sao Paulo', -23.55, -46.63, 'GRU'], CL: ['SCL', 'Santiago', -33.45, -70.67, 'SCL'],
  CO: ['BOG', 'Bogota', 4.71, -74.07, 'BOG'], EC: ['UIO', 'Quito', -0.18, -78.47, 'UIO'],
  GY: ['GEO', 'Georgetown', 6.8, -58.16, 'GEO'], PY: ['ASU', 'Asuncion', -25.26, -57.58, 'ASU'],
  PE: ['LIM', 'Lima', -12.05, -77.04, 'LIM'], SR: ['PBM', 'Paramaribo', 5.85, -55.2, 'PBM'],
  UY: ['MVD', 'Montevideo', -34.9, -56.16, 'MVD'], VE: ['CCS', 'Caracas', 10.48, -66.9, 'CCS'],
  BZ: ['BZE', 'Belize City', 17.5, -88.2, 'BZE'], GT: ['GUA', 'Guatemala City', 14.63, -90.51, 'GUA'],
  HN: ['SAP', 'San Pedro Sula', 15.5, -88.03, 'SAP'], SV: ['SAL', 'San Salvador', 13.69, -89.22, 'SAL'],
  NI: ['MGA', 'Managua', 12.11, -86.24, 'MGA'], PA: ['PTY', 'Panama City', 8.98, -79.52, 'PTY'],
  CU: ['HAV', 'Havana', 23.11, -82.37, 'HAV'], JM: ['KIN', 'Kingston', 17.97, -76.79, 'KIN'],
  HT: ['PAP', 'Port-au-Prince', 18.54, -72.34, 'PAP'], AG: ['ANU', "St. John's", 17.12, -61.85, 'ANU'],
  BB: ['BGI', 'Bridgetown', 13.1, -59.61, 'BGI'], DM: ['DOM', 'Roseau', 15.3, -61.39, 'DOM'],
  GD: ['GND', "St. George's", 12.06, -61.75, 'GND'], KN: ['SKB', 'Basseterre', 17.3, -62.72, 'SKB'],
  LC: ['SLU', 'Castries', 14.01, -60.99, 'UVF'], VC: ['SVD', 'Kingstown', 13.16, -61.23, 'SVD'],
  TT: ['POS', 'Port of Spain', 10.66, -61.51, 'POS'], AU: ['SYD', 'Sydney', -33.87, 151.21, 'SYD'],
  NZ: ['AKL', 'Auckland', -36.85, 174.76, 'AKL'], PG: ['POM', 'Port Moresby', -9.44, 147.18, 'POM'],
  FJ: ['NAN', 'Nadi', -17.8, 177.42, 'NAN'], SB: ['HIR', 'Honiara', -9.43, 159.95, 'HIR'],
  VU: ['VLI', 'Port Vila', -17.73, 168.32, 'VLI'], WS: ['APW', 'Apia', -13.83, -171.76, 'APW'],
  TO: ['TBU', "Nuku'alofa", -21.14, -175.2, 'TBU'], KI: ['TRW', 'Tarawa', 1.33, 172.98, 'TRW'],
  FM: ['PNI', 'Pohnpei', 6.96, 158.21, 'PNI'], MH: ['MAJ', 'Majuro', 7.09, 171.38, 'MAJ'],
  PW: ['ROR', 'Koror', 7.37, 134.54, 'ROR'], NR: ['INU', 'Yaren', -0.55, 166.92, 'INU'],
  TV: ['FUN', 'Funafuti', -8.52, 179.2, 'FUN'], IS: ['REK', 'Reykjavik', 64.15, -21.94, 'KEF'],
  SE: ['STO', 'Stockholm', 59.33, 18.07, 'ARN'], FI: ['HEL', 'Helsinki', 60.17, 24.94, 'HEL'],
  DK: ['CPH', 'Copenhagen', 55.68, 12.57, 'CPH'], NL: ['AMS', 'Amsterdam', 52.37, 4.9, 'AMS'],
  BE: ['BRU', 'Brussels', 50.85, 4.35, 'BRU'], LU: ['LUX', 'Luxembourg', 49.61, 6.13, 'LUX'],
  MC: ['NCE', 'Nice', 43.7, 7.27, 'NCE', 'FR'], AD: ['BCN', 'Barcelona', 41.39, 2.17, 'BCN', 'ES'],
  LI: ['ZRH', 'Zurich', 47.38, 8.54, 'ZRH', 'CH'], SM: ['RMI', 'Rimini', 44.06, 12.57, 'RMI', 'IT'],
  MT: ['MLA', 'Valletta', 35.9, 14.51, 'MLA'], EE: ['TLL', 'Tallinn', 59.44, 24.75, 'TLL'],
  LV: ['RIX', 'Riga', 56.95, 24.11, 'RIX'], LT: ['VNO', 'Vilnius', 54.69, 25.28, 'VNO'],
  BY: ['MSQ', 'Minsk', 53.9, 27.56, 'MSQ'], UA: ['IEV', 'Kyiv', 50.45, 30.52, 'KBP'],
  MD: ['KIV', 'Chisinau', 47.01, 28.86, 'KIV'], RU: ['MOW', 'Moscow', 55.76, 37.62, 'SVO'],
  SI: ['LJU', 'Ljubljana', 46.06, 14.51, 'LJU'], BA: ['SJJ', 'Sarajevo', 43.86, 18.41, 'SJJ'],
  RS: ['BEG', 'Belgrade', 44.79, 20.45, 'BEG'], ME: ['TGD', 'Podgorica', 42.44, 19.26, 'TGD'],
  AL: ['TIA', 'Tirana', 41.33, 19.82, 'TIA'], MK: ['SKP', 'Skopje', 41.99, 21.43, 'SKP'],
  CY: ['LCA', 'Larnaca', 34.92, 33.63, 'LCA'], GE: ['TBS', 'Tbilisi', 41.72, 44.79, 'TBS'],
  AM: ['EVN', 'Yerevan', 40.18, 44.51, 'EVN'], AZ: ['BAK', 'Baku', 40.41, 49.87, 'GYD'],
  SY: ['DAM', 'Damascus', 33.51, 36.29, 'DAM'], LB: ['BEY', 'Beirut', 33.89, 35.5, 'BEY'],
  IL: ['TLV', 'Tel Aviv', 32.09, 34.78, 'TLV'], JO: ['AMM', 'Amman', 31.95, 35.93, 'AMM'],
  IQ: ['BGW', 'Baghdad', 33.31, 44.36, 'BGW'], IR: ['THR', 'Tehran', 35.69, 51.39, 'IKA'],
  KW: ['KWI', 'Kuwait City', 29.38, 47.99, 'KWI'], BH: ['BAH', 'Manama', 26.23, 50.59, 'BAH'],
  QA: ['DOH', 'Doha', 25.29, 51.53, 'DOH'], AE: ['DXB', 'Dubai', 25.2, 55.27, 'DXB'],
  OM: ['MCT', 'Muscat', 23.59, 58.41, 'MCT'], YE: ['SAH', 'Sanaa', 15.37, 44.19, 'SAH'],
  SA: ['RUH', 'Riyadh', 24.71, 46.68, 'RUH'], KZ: ['ALA', 'Almaty', 43.24, 76.89, 'ALA'],
  UZ: ['TAS', 'Tashkent', 41.3, 69.24, 'TAS'], TM: ['ASB', 'Ashgabat', 37.96, 58.33, 'ASB'],
  KG: ['FRU', 'Bishkek', 42.87, 74.59, 'FRU'], TJ: ['DYU', 'Dushanbe', 38.56, 68.77, 'DYU'],
  AF: ['KBL', 'Kabul', 34.56, 69.21, 'KBL'], PK: ['KHI', 'Karachi', 24.86, 67.01, 'KHI'],
  IN: ['DEL', 'Delhi', 28.61, 77.21, 'DEL'], NP: ['KTM', 'Kathmandu', 27.72, 85.32, 'KTM'],
  BT: ['PBH', 'Paro', 27.43, 89.42, 'PBH'], BD: ['DAC', 'Dhaka', 23.81, 90.41, 'DAC'],
  LK: ['CMB', 'Colombo', 6.93, 79.86, 'CMB'], MV: ['MLE', 'Male', 4.18, 73.51, 'MLE'],
  MN: ['ULN', 'Ulaanbaatar', 47.89, 106.91, 'UBN'], CN: ['BJS', 'Beijing', 39.9, 116.41, 'PEK'],
  KP: ['FNJ', 'Pyongyang', 39.04, 125.76, 'FNJ'], KR: ['SEL', 'Seoul', 37.57, 126.98, 'ICN'],
  JP: ['TYO', 'Tokyo', 35.68, 139.69, 'NRT'], MM: ['RGN', 'Yangon', 16.87, 96.2, 'RGN'],
  TH: ['BKK', 'Bangkok', 13.76, 100.5, 'BKK'], LA: ['VTE', 'Vientiane', 17.98, 102.63, 'VTE'],
  KH: ['PNH', 'Phnom Penh', 11.56, 104.93, 'KTI'], VN: ['SGN', 'Ho Chi Minh City', 10.82, 106.63, 'SGN'],
  MY: ['KUL', 'Kuala Lumpur', 3.14, 101.69, 'KUL'], SG: ['SIN', 'Singapore', 1.35, 103.82, 'SIN'],
  BN: ['BWN', 'Bandar Seri Begawan', 4.9, 114.94, 'BWN'], ID: ['JKT', 'Jakarta', -6.21, 106.85, 'CGK'],
  TL: ['DIL', 'Dili', -8.56, 125.57, 'DIL'], PH: ['MNL', 'Manila', 14.6, 120.98, 'MNL'],
  MA: ['CAS', 'Casablanca', 33.57, -7.59, 'CMN'], DZ: ['ALG', 'Algiers', 36.75, 3.06, 'ALG'],
  LY: ['TIP', 'Tripoli', 32.89, 13.19, 'MJI'], EG: ['CAI', 'Cairo', 30.04, 31.24, 'CAI'],
  SD: ['KRT', 'Khartoum', 15.5, 32.56, 'KRT'], MR: ['NKC', 'Nouakchott', 18.08, -15.98, 'NKC'],
  ML: ['BKO', 'Bamako', 12.64, -8.0, 'BKO'], NE: ['NIM', 'Niamey', 13.51, 2.11, 'NIM'],
  SN: ['DKR', 'Dakar', 14.72, -17.47, 'DSS'], GM: ['BJL', 'Banjul', 13.45, -16.58, 'BJL'],
  GW: ['OXB', 'Bissau', 11.86, -15.6, 'OXB'], GN: ['CKY', 'Conakry', 9.64, -13.58, 'CKY'],
  SL: ['FNA', 'Freetown', 8.48, -13.23, 'FNA'], LR: ['MLW', 'Monrovia', 6.3, -10.8, 'ROB'],
  CI: ['ABJ', 'Abidjan', 5.36, -4.01, 'ABJ'], BF: ['OUA', 'Ouagadougou', 12.37, -1.52, 'OUA'],
  GH: ['ACC', 'Accra', 5.6, -0.19, 'ACC'], TG: ['LFW', 'Lome', 6.13, 1.22, 'LFW'],
  BJ: ['COO', 'Cotonou', 6.37, 2.39, 'COO'], NG: ['LOS', 'Lagos', 6.52, 3.38, 'LOS'],
  CV: ['RAI', 'Praia', 14.93, -23.51, 'RAI'], TD: ['NDJ', "N'Djamena", 12.13, 15.06, 'NDJ'],
  CF: ['BGF', 'Bangui', 4.39, 18.56, 'BGF'], CM: ['DLA', 'Douala', 4.05, 9.77, 'DLA'],
  GQ: ['SSG', 'Malabo', 3.75, 8.78, 'SSG'], GA: ['LBV', 'Libreville', 0.42, 9.47, 'LBV'],
  CG: ['BZV', 'Brazzaville', -4.26, 15.24, 'BZV'], CD: ['FIH', 'Kinshasa', -4.44, 15.27, 'FIH'],
  ST: ['TMS', 'Sao Tome', 0.34, 6.73, 'TMS'], AO: ['LAD', 'Luanda', -8.84, 13.23, 'LAD'],
  SS: ['JUB', 'Juba', 4.85, 31.58, 'JUB'], ER: ['ASM', 'Asmara', 15.32, 38.93, 'ASM'],
  ET: ['ADD', 'Addis Ababa', 9.03, 38.74, 'ADD'], DJ: ['JIB', 'Djibouti', 11.59, 43.15, 'JIB'],
  SO: ['MGQ', 'Mogadishu', 2.05, 45.32, 'MGQ'], KE: ['NBO', 'Nairobi', -1.29, 36.82, 'NBO'],
  UG: ['EBB', 'Entebbe', 0.05, 32.44, 'EBB'], RW: ['KGL', 'Kigali', -1.95, 30.06, 'KGL'],
  BI: ['BJM', 'Bujumbura', -3.36, 29.36, 'BJM'], TZ: ['DAR', 'Dar es Salaam', -6.79, 39.21, 'DAR'],
  MZ: ['MPM', 'Maputo', -25.97, 32.57, 'MPM'], MW: ['LLW', 'Lilongwe', -13.96, 33.79, 'LLW'],
  ZM: ['LUN', 'Lusaka', -15.39, 28.32, 'LUN'], ZW: ['HRE', 'Harare', -17.83, 31.05, 'HRE'],
  MG: ['TNR', 'Antananarivo', -18.88, 47.51, 'TNR'], KM: ['YVA', 'Moroni', -11.7, 43.26, 'HAH'],
  MU: ['MRU', 'Mauritius', -20.43, 57.68, 'MRU'], SC: ['SEZ', 'Mahe', -4.67, 55.52, 'SEZ'],
  NA: ['WDH', 'Windhoek', -22.56, 17.08, 'WDH'], BW: ['GBE', 'Gaborone', -24.65, 25.91, 'GBE'],
  ZA: ['JNB', 'Johannesburg', -26.2, 28.05, 'JNB'], LS: ['MSU', 'Maseru', -29.31, 27.48, 'MSU'],
  SZ: ['SHO', 'Manzini', -26.5, 31.38, 'SHO'],
}
const FALLBACK_RESTRICTED = new Set(['KP', 'UA', 'YE', 'SY', 'LY', 'AF', 'SD', 'SS', 'SO', 'RU', 'BY'])
const FALLBACK_GATEWAY_CENTROID = { MC: [43.74, 7.42], AD: [42.55, 1.6], LI: [47.16, 9.55], SM: [43.94, 12.46] }

function loadCatalog() {
  const targetsPath = join(CONFIG, 'targets.json')
  if (existsSync(targetsPath)) {
    const t = readJson(targetsPath)
    console.log(`[sample-data] catalog: config/targets.json (${t.counts.cities} cities, ${t.counts.routes} routes)`)
    return t.nations
  }
  console.log('[sample-data] catalog: built-in fallback (config/targets.json not found)')
  return master.nations.map((n) => {
    const row = FALLBACK_CITIES[n.iso2]
    if (!row) throw new Error(`no fallback city for ${n.iso2}`)
    const [code, name, lat, lon, airport, host] = row
    const isGateway = Boolean(host)
    const note = isGateway ? `${n.name} has no airport; ${name} (${airport}) is the nearest gateway.` : null
    const c = FALLBACK_GATEWAY_CENTROID[n.iso2]
    return {
      iso2: n.iso2, name: n.name, region: n.region, continent: n.continent,
      centroid: c ? { lat: c[0], lon: c[1] } : { lat, lon },
      is_gateway: isGateway, gateway_note: note,
      restricted: FALLBACK_RESTRICTED.has(n.iso2),
      restriction_note: FALLBACK_RESTRICTED.has(n.iso2) ? 'Restricted or sparse airspace; monitored for completeness.' : null,
      cities: [{ code, name, lat, lon, airports: [airport], is_gateway: isGateway, gateway_note: note, located_in_iso2: host ?? n.iso2 }],
    }
  })
}
const NATIONS = loadCatalog()
if (NATIONS.length !== 167) throw new Error(`expected 167 nations, got ${NATIONS.length}`)

// ---------------------------------------------------------------- scenario knobs
const REGION_CARRIERS = {
  'South America': ['LA', 'AV', 'CM', 'AA', 'UA', 'DL', 'AR', 'B6'],
  'Central America': ['CM', 'AV', 'AA', 'UA', 'DL', 'B6', 'NK'],
  Caribbean: ['B6', 'AA', 'DL', 'UA', 'BW', 'NK', 'JY'],
  Oceania: ['QF', 'NZ', 'FJ', 'UA', 'DL', 'AA', 'HA', 'CX'],
  Europe: ['FI', 'SK', 'AY', 'KL', 'AF', 'LH', 'LX', 'BA', 'TP', 'TK', 'LO', 'DL', 'UA', 'AA', 'N0', 'EI', 'IB', 'AZ', 'OS'],
  'Middle East & Caucasus': ['TK', 'EK', 'QR', 'EY', 'LY', 'RJ', 'SV', 'GF', 'WY', 'LH', 'A9', 'J2'],
  'Central Asia': ['TK', 'HY', 'KC', 'LH', 'EK', 'QR'],
  'South Asia': ['AI', 'EK', 'QR', 'EY', 'TK', 'UL', 'BG'],
  'East Asia': ['NH', 'JL', 'KE', 'OZ', 'CA', 'MU', 'CZ', 'UA', 'DL', 'CX', 'BR', 'CI', 'OM'],
  'Southeast Asia': ['SQ', 'TG', 'VN', 'PR', 'MH', 'GA', 'CX', 'BR', 'KE', 'NH', 'QR', 'EK', 'TK'],
  'North Africa': ['AT', 'MS', 'AH', 'TK', 'AF', 'LH'],
  'West Africa': ['ET', 'AT', 'DL', 'UA', 'HF', 'KP', 'VR', 'TK', 'AF', 'BA'],
  'Central Africa': ['ET', 'AF', 'SN', 'TK', 'KQ', 'AT', 'QR'],
  'East Africa': ['ET', 'KQ', 'QR', 'EK', 'TK', 'WB', 'KL'],
  'Southern Africa': ['SA', 'DL', 'UA', 'ET', 'QR', 'EK', 'KL', 'BA', '4Z'],
}
const FALLBACK_AIRLINES = {
  LA: 'LATAM Airlines', AV: 'Avianca', CM: 'Copa Airlines', AA: 'American Airlines', UA: 'United Airlines',
  DL: 'Delta', AR: 'Aerolineas Argentinas', B6: 'jetBlue', NK: 'Spirit Airlines', BW: 'Caribbean Airlines',
  JY: 'InterCaribbean Airways', QF: 'Qantas', NZ: 'Air New Zealand', FJ: 'Fiji Airways', HA: 'Hawaiian Airlines',
  CX: 'Cathay Pacific', FI: 'Icelandair', SK: 'SAS Scandinavian', AY: 'Finnair', KL: 'KLM', AF: 'Air France',
  LH: 'Lufthansa', LX: 'SWISS', BA: 'British Airways', TP: 'TAP Air Portugal', TK: 'Turkish Airlines',
  LO: 'LOT Polish', N0: 'Norse Atlantic Airways', EI: 'Aer Lingus', IB: 'Iberia', AZ: 'ITA Airways',
  OS: 'Austrian Airlines', EK: 'Emirates', QR: 'Qatar Airways', EY: 'Etihad Airways', LY: 'EL AL',
  RJ: 'Royal Jordanian', SV: 'Saudia', GF: 'Gulf Air', WY: 'Oman Air', A9: 'Georgian Airways',
  J2: 'Azerbaijan Airlines', HY: 'Uzbekistan Airways', KC: 'Air Astana', AI: 'Air India', UL: 'SriLankan Airlines',
  BG: 'Biman Bangladesh Airlines', NH: 'All Nippon Airways', JL: 'Japan Airlines', KE: 'Korean Air',
  OZ: 'Asiana Airlines', CA: 'Air China', MU: 'China Eastern', CZ: 'China Southern Airlines', BR: 'EVA Air',
  CI: 'China Airlines', OM: 'MIAT Mongolian Airlines', SQ: 'Singapore Airlines', TG: 'THAI Airways',
  VN: 'Vietnam Airlines', PR: 'Philippine Airlines', MH: 'Malaysia Airlines', GA: 'Garuda Indonesia',
  AT: 'Royal Air Maroc', MS: 'Egyptair', AH: 'Air Algerie', ET: 'Ethiopian Airlines', HF: "Air Cote D'Ivoire",
  KP: 'ASKY Airlines', VR: 'Cabo Verde Airlines', SN: 'Brussels Airlines', KQ: 'Kenya Airways', WB: 'RwandAir',
  SA: 'South African Airways', '4Z': 'Airlink',
}
const airlineName = (code) => airlineNames[code] ?? FALLBACK_AIRLINES[code] ?? null
const ORIGIN_FACTOR = { EWR: 1.0, JFK: 0.97, PHL: 1.05, IAD: 1.02, BWI: 0.99, DCA: 1.09 }
const NONSTOP_NATIONS = new Set([
  'IS', 'SE', 'FI', 'DK', 'NL', 'BE', 'MC', 'AD', 'LI', 'MT', 'IL', 'JO', 'QA', 'AE', 'SA', 'KW', 'IN', 'PK',
  'JP', 'KR', 'CN', 'SG', 'TH', 'PH', 'VN', 'MA', 'EG', 'ET', 'GH', 'NG', 'SN', 'ZA', 'KE', 'BR', 'AR', 'CL',
  'CO', 'PE', 'EC', 'PA', 'GT', 'SV', 'HN', 'BZ', 'CU', 'JM', 'AG', 'BB', 'TT', 'LC', 'GD', 'KN', 'AU', 'NZ',
])

/** Nation scenario: 'live' | 'warming' | 'nodata' (deterministic per ISO2). */
function scenarioFor(n) {
  if (n.is_gateway) return 'live'
  if (n.restricted) return ['UA', 'RU', 'IR', 'HT'].includes(n.iso2) ? 'warming' : 'nodata'
  const h = hashStr(`${n.iso2}:${SEED}`)
  return h < 0.64 ? 'live' : h < 0.86 ? 'warming' : 'nodata'
}

function pickDrop() {
  const r = rand()
  if (r < 0.07) return between(30, 45) // STEAL
  if (r < 0.2) return between(15, 30) // GREAT_DEAL
  if (r < 0.4) return between(5, 15) // GOOD_DEAL
  if (r < 0.68) return between(-5, 5) // TYPICAL
  if (r < 0.89) return between(-20, -5) // ABOVE_AVG
  return between(-42, -20) // OVERPRICED
}

function makeSeries(basePrice, priorDays, endOffset) {
  // Daily lowest prices for `priorDays` distinct prior days ending `endOffset` days before today,
  // with occasional gaps (no observation that day).
  const series = new Map()
  let day = addDays(TODAY, -endOffset)
  let level = basePrice * between(0.95, 1.05)
  let filled = 0
  while (filled < priorDays) {
    if (!chance(0.12)) {
      level = level * (1 + gauss() * 0.025) * 0.98 + basePrice * 0.02
      series.set(day, Math.max(39, Math.round(level * (1 + gauss() * 0.045))))
      filled++
    }
    day = addDays(day, -1)
  }
  return series
}

function baselineOf(series) {
  const prior = [...series.entries()].filter(([d]) => d < TODAY).map(([, v]) => v)
  if (prior.length === 0) return null
  return {
    median: round1(median(prior)),
    p25: round1(p25(prior)),
    min: Math.min(...prior),
    max: Math.max(...prior),
    sample_days: prior.length,
  }
}

function sparklineOf(series) {
  if (series.size === 0) return null
  const start0 = addDays(TODAY, -(SPARKLINE_DAYS - 1))
  const values = []
  for (let i = 0; i < SPARKLINE_DAYS; i++) {
    const d = addDays(start0, i)
    values.push(series.has(d) ? series.get(d) : null)
  }
  let lead = 0
  while (lead < values.length && values[lead] === null) lead++
  if (lead === values.length) return null
  return { start: addDays(start0, lead), values: values.slice(lead) }
}

function googleFlightsLink(origin, dest, depart, ret) {
  const q = `Flights to ${dest.toUpperCase()} from ${origin.toUpperCase()} on ${depart} through ${ret}`
  return `https://www.google.com/travel/flights?q=${encodeURIComponent(q).replace(/%20/g, '+')}`
}

function pickSource() {
  const r = rand()
  if (r < 0.55) return 'travelpayouts_dates'
  if (r < 0.83) return 'travelpayouts_latest'
  if (r < 0.95) return 'serpapi_explore'
  return 'demo'
}

function makeFare(n, city, cityRank, origin, km, price, window, fresh) {
  const nights = window === 'strict' ? intBetween(SETTINGS.nights_min, SETTINGS.nights_max) : intBetween(SETTINGS.flex_nights_min, SETTINGS.flex_nights_max)
  let depart = addDays(TODAY, intBetween(9, 210))
  if (chance(0.78)) {
    const want = chance(0.55) ? 4 : 5 // THU / FRI
    while (new Date(dayMs(depart)).getUTCDay() !== want) depart = addDays(depart, 1)
  }
  const ret = addDays(depart, nights)
  const weekdayMatch = ['THU', 'FRI'].includes(weekday(depart)) && ['SUN', 'MON', 'TUE'].includes(weekday(ret))
  const nonstopEligible =
    cityRank === 0 &&
    NONSTOP_NATIONS.has(n.iso2) &&
    (['JFK', 'EWR', 'IAD'].includes(origin.iata) || (['Caribbean', 'Central America'].includes(n.region) && origin.iata !== 'DCA'))
  const stops = nonstopEligible && chance(0.6) ? 0 : chance(0.72) ? 1 : 2
  const carriers = REGION_CARRIERS[n.region] ?? ['UA', 'DL', 'AA']
  const airline = chance(0.94) ? pick(carriers) : null
  const source = pickSource()
  const observedMs = fresh ? RUN_START_MS : RUN_START_MS - intBetween(1, 10) * CAD_MS
  const foundAt = source.startsWith('travelpayouts') ? isoUtc(observedMs - intBetween(1, 40) * 3_600_000) : null
  const destAirport = chance(0.9) ? pick(city.airports) : null
  const ddmm = (d) => d.slice(8, 10) + d.slice(5, 7)
  return {
    price_usd: price,
    depart_date: depart,
    return_date: ret,
    nights,
    window,
    weekday_match: weekdayMatch,
    airline,
    airline_name: airline ? airlineName(airline) : null,
    stops: chance(0.97) ? stops : null,
    duration_minutes: chance(0.9) ? Math.round(km / 13.2 + stops * 115 + 45) : null,
    dest_airport: destAirport,
    source,
    found_at: foundAt,
    observed_at: isoUtc(observedMs),
    google_flights_link: googleFlightsLink(origin.iata, destAirport ?? city.code, depart, ret),
    aviasales_link: source.startsWith('travelpayouts') ? `https://www.aviasales.com/search/${origin.iata}${ddmm(depart)}${destAirport ?? city.code}${ddmm(ret)}1` : null,
  }
}

const EMPTY_SCORES = { drop_pct: null, deal_score: null, tier: null, color: null, provisional_value_score: null, provisional_color: null }

// ---------------------------------------------------------------- build every route (all 167 nations x cities x 6 origins)
/** @type {Array<object>} internal route records */
const routes = []
for (const n of NATIONS) {
  const scenario = scenarioFor(n)
  const nationWarm = intBetween(1, 6)
  n.cities.forEach((city, cityRank) => {
    const cityFactor = between(0.82, 1.28)
    for (const origin of ORIGINS) {
      const km = haversineKm(origin.lat, origin.lon, city.lat, city.lon)
      const base = Math.round((150 + 0.071 * km + (km > 9000 ? 140 : 0)) * cityFactor * ORIGIN_FACTOR[origin.iata])
      const flexBias = n.is_gateway ? 0.35 : 0.13
      const window = chance(flexBias) ? 'flex' : 'strict'
      const r = { key: `${origin.iata}-${city.code}`, nation: n, city, cityRank, origin, km, status: 'NO_DATA', fare: null, baseline: null, sparkline: null, sample_days: 0, scores: { ...EMPTY_SCORES } }
      let hasFare = false
      let priorDays = 0
      if (scenario === 'live') {
        hasFare = chance(n.restricted ? 0.4 : 0.8)
        priorDays = chance(0.83) ? intBetween(7, 58) : intBetween(0, 6)
      } else if (scenario === 'warming') {
        hasFare = chance(n.restricted ? 0.35 : 0.62)
        priorDays = intBetween(0, nationWarm)
      }
      if (hasFare) {
        const fresh = chance(0.86)
        const series = priorDays > 0 ? makeSeries(base, priorDays, 1) : new Map()
        const baseline = baselineOf(series)
        let price
        if (baseline && priorDays >= SETTINGS.min_baseline_days) {
          price = Math.max(49, Math.round(baseline.median * (1 - pickDrop() / 100)))
        } else {
          price = Math.max(49, Math.round(base * between(0.82, 1.2)))
        }
        if (fresh) series.set(TODAY, price)
        r.fare = makeFare(n, city, cityRank, origin, km, price, window, fresh)
        r.baseline = baseline
        r.sample_days = baseline ? baseline.sample_days : 0
        r.sparkline = sparklineOf(series)
        r.status = r.sample_days >= SETTINGS.min_baseline_days ? 'VERIFIED' : 'WARMING_UP'
        if (r.status === 'VERIFIED') {
          const drop = round1(((baseline.median - price) / baseline.median) * 100)
          const score = dealScore(drop)
          r.scores.drop_pct = drop
          r.scores.deal_score = score
          r.scores.tier = classifyTier(drop)
          r.scores.color = scoreColor(score)
        }
      } else if (chance(scenario === 'nodata' ? 0.3 : 0.18)) {
        // Expired fares leave history behind: NO_DATA with a baseline + sparkline.
        const series = makeSeries(base, intBetween(2, 20), intBetween(4, 30))
        r.baseline = baselineOf(series)
        r.sample_days = r.baseline ? r.baseline.sample_days : 0
        r.sparkline = sparklineOf(series)
      }
      routes.push(r)
    }
  })
}

// ---------------------------------------------------------------- §7.5 provisional value score
const BANDS = [0, 2500, 5000, 7500, 10000, 12500, Infinity]
const bandOf = (km) => BANDS.findIndex((lo, i) => km >= lo && km < BANDS[i + 1])
const withFares = routes.filter((r) => r.fare)
for (const r of withFares) r.ppk = r.fare.price_usd / r.km
for (const r of withFares) {
  const sameWindow = withFares.filter((x) => x.fare.window === r.fare.window)
  let peers = sameWindow.filter((x) => bandOf(x.km) === bandOf(r.km))
  if (peers.length < 5) peers = sameWindow
  const n = peers.length
  let ppkScore = 50
  if (n > 1) {
    const less = peers.filter((x) => x.ppk < r.ppk).length
    const equal = peers.filter((x) => x.ppk === r.ppk).length
    const rank = (less + 0.5 * (equal - 1)) / (n - 1)
    ppkScore = 100 * (1 - rank)
  }
  const cityPrices = withFares.filter((x) => x.city.code === r.city.code && x.fare.window === r.fare.window).map((x) => x.fare.price_usd)
  let spreadScore = 50
  if (cityPrices.length >= 2) {
    const cm = median(cityPrices)
    const spreadPct = ((cm - r.fare.price_usd) / cm) * 100
    spreadScore = Math.min(100, Math.max(0, 50 + (spreadPct * 50) / SETTINGS.clamp_pct))
  }
  const pv = round1(0.6 * ppkScore + 0.4 * spreadScore)
  r.scores.provisional_value_score = pv
  r.scores.provisional_color = scoreColor(pv)
}

// ---------------------------------------------------------------- views + §7.6 aggregations
const ORIGIN_INDEX = Object.fromEntries(SETTINGS.origins.map((o, i) => [o, i]))

function routeRef(r) {
  return {
    key: r.key, origin: r.origin.iata, city: r.city.code, city_name: r.city.name, iso2: r.nation.iso2, nation: r.nation.name,
    status: r.status, window: r.fare.window, price_usd: r.fare.price_usd, depart_date: r.fare.depart_date,
    return_date: r.fare.return_date, nights: r.fare.nights, sample_days: r.sample_days, ...r.scores,
  }
}
/** City/route "best": VERIFIED with max deal_score, else cheapest; ties -> canonical origin order. */
function bestOf(list) {
  const verified = list.filter((r) => r.status === 'VERIFIED')
  const cmp = verified.length
    ? (a, b) => b.scores.deal_score - a.scores.deal_score || ORIGIN_INDEX[a.origin.iata] - ORIGIN_INDEX[b.origin.iata]
    : (a, b) => a.fare.price_usd - b.fare.price_usd || ORIGIN_INDEX[a.origin.iata] - ORIGIN_INDEX[b.origin.iata]
  const pool = verified.length ? verified : list.filter((r) => r.fare)
  return pool.length ? [...pool].sort(cmp)[0] : null
}
const cheapestOf = (list) => {
  const pool = list.filter((r) => r.fare)
  return pool.length ? pool.reduce((a, b) => (b.fare.price_usd < a.fare.price_usd ? b : a)) : null
}
const bestDealOf = (list) => {
  const pool = list.filter((r) => r.status === 'VERIFIED')
  return pool.length ? pool.reduce((a, b) => (b.scores.deal_score > a.scores.deal_score ? b : a)) : null
}
const statusRank = { VERIFIED: 2, WARMING_UP: 1, NO_DATA: 0 }

const byCity = new Map()
for (const r of routes) {
  if (!byCity.has(r.city.code)) byCity.set(r.city.code, [])
  byCity.get(r.city.code).push(r)
}
const cityBest = new Map()
for (const [code, list] of byCity) cityBest.set(code, bestOf(list))

const nationSummaries = []
const nationBundles = []
const points = []
const arcs = []
for (const n of NATIONS) {
  const nRoutes = routes.filter((r) => r.nation === n)
  const verified = nRoutes.filter((r) => r.status === 'VERIFIED')
  const fares = nRoutes.filter((r) => r.fare)
  const cheapest = cheapestOf(nRoutes)
  const bestDeal = bestDealOf(nRoutes)
  const summary = {
    iso2: n.iso2, name: n.name, region: n.region, continent: n.continent,
    centroid: { lat: n.centroid.lat, lon: n.centroid.lon },
    is_gateway: n.is_gateway, gateway_note: n.gateway_note,
    restricted: n.restricted, restriction_note: n.restriction_note,
    coverage: verified.length ? 'LIVE' : fares.length ? 'WARMING_UP' : 'NO_DATA',
    city_count: n.cities.length, cities: n.cities.map((c) => c.code),
    routes_total: nRoutes.length, routes_with_fares: fares.length, routes_verified: verified.length,
    warmup_days: fares.length ? Math.max(...fares.map((r) => r.sample_days)) : 0,
    cheapest: cheapest ? routeRef(cheapest) : null,
    best_deal: bestDeal ? routeRef(bestDeal) : null,
    best_origin: bestDeal?.origin.iata ?? cheapest?.origin.iata ?? null,
  }
  nationSummaries.push(summary)

  const cities = n.cities.map((city) => {
    const list = byCity.get(city.code)
    const best = cityBest.get(city.code)
    const status = list.reduce((s, r) => (statusRank[r.status] > statusRank[s] ? r.status : s), 'NO_DATA')
    points.push({
      city: city.code, city_name: city.name, iso2: n.iso2, nation: n.name, lat: city.lat, lon: city.lon,
      is_gateway: city.is_gateway, status, best: best ? routeRef(best) : null,
    })
    for (const r of list) {
      if (!r.fare) continue
      arcs.push({
        key: r.key, origin: r.origin.iata, city: city.code, iso2: n.iso2, status: r.status, window: r.fare.window,
        price_usd: r.fare.price_usd, depart_date: r.fare.depart_date, return_date: r.fare.return_date, nights: r.fare.nights,
        stops: r.fare.stops, airline: r.fare.airline, sample_days: r.sample_days, is_city_best: r === best, ...r.scores,
      })
    }
    return {
      code: city.code, name: city.name, lat: city.lat, lon: city.lon, airports: [...city.airports],
      is_gateway: city.is_gateway, gateway_note: city.gateway_note, located_in_iso2: city.located_in_iso2,
      status, best: best ? routeRef(best) : null,
      routes: list.map((r) => ({
        key: r.key, origin: r.origin.iata, city: city.code, status: r.status, fare: r.fare, baseline: r.baseline,
        sample_days: r.sample_days, required_days: SETTINGS.min_baseline_days, is_best: r === best, sparkline: r.sparkline,
        ...r.scores,
      })),
    }
  })
  nationBundles.push({ schema_version: 1, mode: 'demo', nation: summary, cities })
}

// ---------------------------------------------------------------- global stats + coverage
const verifiedAll = routes.filter((r) => r.status === 'VERIFIED')
const warmingAll = routes.filter((r) => r.status === 'WARMING_UP')
const faresAll = routes.filter((r) => r.fare)
const globalCheapest = cheapestOf(routes)
const globalBest = bestDealOf(routes)
const maturity = faresAll.length ? round1((100 * verifiedAll.length) / faresAll.length) : 0
const stats = {
  nations_total: NATIONS.length,
  cities_total: byCity.size,
  routes_total: routes.length,
  routes_with_fares: faresAll.length,
  routes_verified: verifiedAll.length,
  routes_warming: warmingAll.length,
  nations_live: nationSummaries.filter((s) => s.coverage === 'LIVE').length,
  nations_warming: nationSummaries.filter((s) => s.coverage === 'WARMING_UP').length,
  nations_no_data: nationSummaries.filter((s) => s.coverage === 'NO_DATA').length,
  nations_gateway: nationSummaries.filter((s) => s.is_gateway).length,
  baseline_maturity_pct: maturity,
  deals_count: verifiedAll.filter((r) => DEAL_TIERS.has(r.scores.tier)).length,
  alert_grade_count: verifiedAll.filter((r) => r.fare.window === 'strict' && r.scores.drop_pct >= SETTINGS.alert_min_drop_pct).length,
  cheapest: globalCheapest ? routeRef(globalCheapest) : null,
  best_deal: globalBest ? routeRef(globalBest) : null,
}
const coverage = {
  nations_total: stats.nations_total, live: stats.nations_live, warming_up: stats.nations_warming, no_data: stats.nations_no_data,
  gateway_mapped: stats.nations_gateway, cities_total: stats.cities_total, routes_total: stats.routes_total,
  routes_with_fares: stats.routes_with_fares, routes_verified: stats.routes_verified, routes_warming: stats.routes_warming,
}

// ---------------------------------------------------------------- telemetry (60 runs, oldest -> newest)
function latencyStats(samples) {
  if (!samples.length) return { n: 0, avg: 0, p50: 0, p95: 0, max: 0 }
  const v = [...samples].sort((a, b) => a - b)
  const rank = (p) => v[Math.max(0, Math.ceil((p / 100) * v.length) - 1)] // nearest-rank
  return { n: v.length, avg: Math.round(v.reduce((a, b) => a + b, 0) / v.length), p50: Math.round(rank(50)), p95: Math.round(rank(95)), max: Math.round(v[v.length - 1]) }
}
function latencySamples(n, center) {
  const out = []
  for (let i = 0; i < n; i++) out.push(Math.max(60, center * Math.exp(gauss() * 0.55)))
  return out
}
const counts = (total, errors, http429, retries) => ({ total, ok: total - errors, errors, http_429: http429, retries })

const runs = []
const ERROR_RUN = MAX_RUNS - 23 // one auth failure in the history window
for (let i = 0; i < MAX_RUNS; i++) {
  const isCurrent = i === MAX_RUNS - 1
  const slotMs = Math.floor(RUN_START_MS / CAD_MS) * CAD_MS - (MAX_RUNS - 1 - i) * CAD_MS
  const startMs = isCurrent ? RUN_START_MS : slotMs + intBetween(70, 900) * 1000
  const progress = i / (MAX_RUNS - 1)
  const diurnal = 1 + 0.18 * Math.sin((i / 4) * 2 * Math.PI)
  const center = (330 + 110 * Math.sin(i / 7) + (i === 41 ? 520 : 0)) * diurnal
  let status = 'HEALTHY'
  const reasons = []
  const notes = []
  let tpStatus = 'ok'
  let serpStatus = 'ok'
  let tpReq
  let tpErrors
  let http429
  let serpReq = 2
  let gapfillReq
  if (i === ERROR_RUN) {
    tpStatus = 'error'
    status = 'ERROR'
    tpReq = 6
    tpErrors = 6
    http429 = 0
    serpReq = 0
    serpStatus = 'skipped'
    gapfillReq = 0
    reasons.push('Travelpayouts auth failed (HTTP 401); stopped calling it this run')
    notes.push('HTTP 401 Unauthorized from /aviasales/v3/prices_for_dates; rotate TRAVELPAYOUTS_TOKEN')
  } else {
    gapfillReq = intBetween(318, 360)
    tpReq = intBetween(18, 24) + gapfillReq
    http429 = chance(0.16) && !isCurrent ? intBetween(1, 4) : 0
    tpErrors = Math.max(0, Math.round(Math.abs(gauss()) * 1.6)) + (i === 41 ? 31 : 0)
    if (http429) {
      tpStatus = 'degraded'
      notes.push(`Rate limited: limiter halved to ${120 / 2} rpm for the rest of the run`)
    }
    if (gapfillReq >= 359) notes.push('Gap-fill request budget exhausted (360); remaining routes rotate to the next run')
  }
  if (i % 17 === 5 && !isCurrent && i !== ERROR_RUN) {
    serpReq = 0
    serpStatus = 'quota_exhausted'
    notes.push('SerpApi daily cap reached (6); enrichment skipped')
  }
  const total = tpReq + serpReq
  const errors = tpErrors
  const retries = http429 + Math.max(0, errors - 1)
  const okCount = total - errors
  const successPct = total ? round1((100 * okCount) / total) : 0
  if (status !== 'ERROR') {
    if (successPct < 50 && total > 0) status = 'ERROR'
    else if (successPct < 90 || http429 > 0) status = 'DEGRADED'
  }
  if (http429) reasons.push(`${http429} HTTP 429 response${http429 > 1 ? 's' : ''}`)
  if (successPct < 90 && status !== 'ERROR') reasons.push(`${round1(100 - successPct)}% of requests failed`)
  const allSamples = latencySamples(total, center)
  const tpSamples = allSamples.slice(0, tpReq)
  const serpSamples = latencySamples(serpReq, 2400)
  const byOrigin = {}
  let originSampleOffset = 0
  ORIGINS.forEach((o, k) => {
    const share = Math.floor(tpReq / 6) + (k < tpReq % 6 ? 1 : 0)
    const samples = tpSamples.slice(originSampleOffset, originSampleOffset + share)
    originSampleOffset += share
    const oErrors = Math.min(share, Math.floor(errors / 6) + (k < errors % 6 ? 1 : 0))
    byOrigin[o.iata] = {
      requests: counts(share, oErrors, k === 5 ? http429 : 0, 0),
      latency_ms: latencyStats(samples.map((s) => s * (o.iata === 'DCA' ? 1.12 : 1))),
      fares_found: i === ERROR_RUN ? 0 : intBetween(90, 260),
    }
  })
  const maturityAt = round1(Math.min(maturity, maturity * (0.35 + 0.65 * progress)))
  const withFaresAt = Math.round(coverage.routes_with_fares * (0.72 + 0.28 * progress))
  const verifiedAt = Math.round((withFaresAt * maturityAt) / 100)
  const runCoverage = i === MAX_RUNS - 1
    ? coverage
    : {
        ...coverage,
        live: Math.round(coverage.live * (0.5 + 0.5 * progress)),
        warming_up: 0,
        no_data: 0,
        routes_with_fares: withFaresAt,
        routes_verified: verifiedAt,
        routes_warming: withFaresAt - verifiedAt,
      }
  if (runCoverage !== coverage) {
    runCoverage.warming_up = Math.min(coverage.nations_total - runCoverage.live, Math.round(coverage.warming_up + (coverage.live - runCoverage.live) * 0.8))
    runCoverage.no_data = coverage.nations_total - runCoverage.live - runCoverage.warming_up
  }
  const durationS = i === ERROR_RUN ? intBetween(14, 30) : intBetween(176, 262)
  const faresFound = i === ERROR_RUN ? 0 : intBetween(780, 1350)
  runs.push({
    run_id: isoUtc(startMs),
    started_at: isoUtc(startMs),
    finished_at: isoUtc(startMs + durationS * 1000),
    duration_s: durationS,
    mode: 'demo',
    status,
    reasons,
    requests: counts(total, errors, http429, retries),
    success_pct: successPct,
    latency_ms: latencyStats(allSamples),
    by_provider: {
      travelpayouts: { status: tpStatus, requests: counts(tpReq, tpErrors, http429, retries), latency_ms: latencyStats(tpSamples) },
      serpapi: { status: serpStatus, requests: counts(serpReq, 0, 0, 0), latency_ms: latencyStats(serpSamples) },
    },
    by_origin: byOrigin,
    stages: {
      bulk: { requests: i === ERROR_RUN ? 6 : tpReq - gapfillReq, fares: i === ERROR_RUN ? 0 : intBetween(640, 1100) },
      gapfill: {
        requests: gapfillReq,
        routes_checked: gapfillReq,
        routes_found: Math.round(gapfillReq * between(0.18, 0.34)),
        routes_pending: Math.max(0, coverage.routes_total - 900 - gapfillReq),
        budget_exhausted: gapfillReq >= 359,
      },
      serpapi: { requests: serpReq, fares: serpReq ? intBetween(12, 48) : 0 },
    },
    fares_found: faresFound,
    routes_updated: i === ERROR_RUN ? 0 : intBetween(420, 880),
    deals_found: i === ERROR_RUN ? 0 : Math.round(stats.deals_count * (0.3 + 0.7 * progress) * between(0.85, 1.1)),
    alerts_sent: i === ERROR_RUN || isCurrent ? 0 : chance(0.35) ? intBetween(1, 4) : 0,
    coverage: runCoverage,
    baseline_maturity_pct: i === MAX_RUNS - 1 ? maturity : maturityAt,
    notes,
  })
}
const current = runs[runs.length - 1]
const lastErrorRun = runs[ERROR_RUN]
const nextRunMs = Math.floor(RUN_START_MS / CAD_MS) * CAD_MS + CAD_MS
const airports = {}
for (const o of ORIGINS) {
  const oRoutes = routes.filter((r) => r.origin === o)
  const bo = current.by_origin[o.iata]
  const oSuccess = bo.requests.total ? (100 * bo.requests.ok) / bo.requests.total : 0
  airports[o.iata] = {
    status: bo.requests.total && oSuccess < 50 ? 'ERROR' : oSuccess < 90 ? 'DEGRADED' : 'HEALTHY',
    routes_tracked: oRoutes.length,
    routes_with_fares: oRoutes.filter((r) => r.fare).length,
    routes_verified: oRoutes.filter((r) => r.status === 'VERIFIED').length,
    requests: bo.requests.total,
    errors: bo.requests.errors,
    avg_latency_ms: bo.latency_ms.avg,
    p95_latency_ms: bo.latency_ms.p95,
  }
}
const month = TODAY.slice(0, 7)
const telemetry = {
  schema_version: 1,
  mode: 'demo',
  generated_at: current.finished_at,
  health: { status: current.status, reasons: current.reasons },
  schedule: { cron: SETTINGS.cron, cadence_hours: SETTINGS.cadence_hours, last_run_at: current.started_at, next_run_at: isoUtc(nextRunMs) },
  current,
  runs,
  providers: {
    travelpayouts: {
      status: current.by_provider.travelpayouts.status,
      last_ok_at: current.finished_at,
      last_error: `HTTP 401 Unauthorized (${lastErrorRun.started_at})`,
      requests: current.by_provider.travelpayouts.requests,
      latency_ms: current.by_provider.travelpayouts.latency_ms,
    },
    serpapi: {
      status: current.by_provider.serpapi.status,
      last_ok_at: current.finished_at,
      last_error: null,
      requests: current.by_provider.serpapi.requests,
      latency_ms: current.by_provider.serpapi.latency_ms,
      quota: {
        month,
        used_this_month: Math.min(SERP.monthly_cap, 2 * Number(TODAY.slice(8, 10)) * 2),
        monthly_cap: SERP.monthly_cap,
        provider_monthly_limit: SERP.provider_monthly_limit,
        day: TODAY,
        used_today: Math.min(SERP.daily_cap, 2 * (Math.floor((RUN_START_MS % DAY_MS) / CAD_MS) + 1)),
        daily_cap: SERP.daily_cap,
        next_origin_index: (2 * runs.length) % 6,
      },
    },
  },
  airports,
  coverage,
  baseline_maturity_pct: maturity,
}

const summary = {
  schema_version: 1,
  mode: 'demo',
  generated_at: current.finished_at,
  settings: SETTINGS,
  origins: ORIGINS.map((o) => ({ iata: o.iata, name: o.name, short_name: o.short_name, metro: o.metro, lat: o.lat, lon: o.lon })),
  stats,
  nations: nationSummaries,
  globe: { points, arcs },
}

// ---------------------------------------------------------------- invariants (fail loudly rather than write bad fixtures)
function assert(cond, msg) {
  if (!cond) throw new Error(`[sample-data] invariant failed: ${msg}`)
}
assert(summary.nations.length === 167, '167 nations')
for (const b of nationBundles) {
  assert(b.cities.length >= 1, `${b.nation.iso2} has cities`)
  for (const c of b.cities) {
    assert(c.routes.length === 6, `${c.code} has 6 routes`)
    assert(c.routes.map((r) => r.origin).join() === SETTINGS.origins.join(), `${c.code} routes in origin order`)
    for (const r of c.routes) {
      assert((r.status === 'VERIFIED') === (r.drop_pct !== null), `${r.key} scores only when VERIFIED`)
      assert((r.fare === null) === (r.status === 'NO_DATA'), `${r.key} fare iff status != NO_DATA`)
    }
  }
}
assert(arcs.length === stats.routes_with_fares, 'one arc per route with a fare')
assert(points.length === stats.cities_total, 'one point per city')

// ---------------------------------------------------------------- write
mkdirSync(join(OUT, 'nations'), { recursive: true })
for (const f of readdirSync(join(OUT, 'nations'))) if (f.endsWith('.json')) rmSync(join(OUT, 'nations', f))
const write = (p, obj) => writeFileSync(p, JSON.stringify(obj) + '\n')
for (const b of nationBundles) write(join(OUT, 'nations', `${b.nation.iso2}.json`), b)
write(join(OUT, 'telemetry.json'), telemetry)
write(summaryPath, summary) // last: its presence marks a complete export

const kb = (p) => `${(readFileSync(p).length / 1024).toFixed(0)} KB`
console.log(
  `[sample-data] wrote ${OUT} (mode "demo"): ${stats.nations_total} nations, ${stats.cities_total} cities, ` +
    `${stats.routes_total} routes, ${stats.routes_with_fares} with fares, ${stats.routes_verified} verified; ` +
    `coverage live/warming/none = ${stats.nations_live}/${stats.nations_warming}/${stats.nations_no_data}; ` +
    `summary ${kb(summaryPath)}, telemetry ${kb(join(OUT, 'telemetry.json'))}`,
)
