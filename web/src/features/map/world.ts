/** Bundled Natural Earth shapes (world-atlas, 1:110m) for the range map and the globe. No map tiles, no external files. */
import type { FeatureCollection, MultiLineString, MultiPolygon, Polygon } from 'geojson'
import { feature, mesh } from 'topojson-client'
import type { GeometryCollection, Topology } from 'topojson-specification'
import countries110m from 'world-atlas/countries-110m.json'

const topology = countries110m as unknown as Topology<{ countries: GeometryCollection<{ name: string }>; land: GeometryCollection }>
const { countries, land } = topology.objects

export type CountryShapes = FeatureCollection<Polygon | MultiPolygon, { name: string }>
export type CountryShape = CountryShapes['features'][number]

/** Every country as an area. */
export const COUNTRIES = feature(topology, countries) as CountryShapes
/** All land in one shape. */
export const LAND = feature(topology, land)
/** The lines between two countries, without the coasts. */
export const BORDERS: MultiLineString = mesh(topology, countries, (a, b) => a !== b)

/** ISO 3166-1 alpha-2 -> numeric (world-atlas feature ids), for the monitored nations, in master order. */
export const ISO_NUMERIC: Readonly<Record<string, string>> = {
  AR: '032', BO: '068', BR: '076', CL: '152', EC: '218', PY: '600', PE: '604', SR: '740', UY: '858', BZ: '084',
  SV: '222', PA: '591', CU: '192', JM: '388', AG: '028', BB: '052', DM: '212', GD: '308', KN: '659', LC: '662',
  VC: '670', AU: '036', NZ: '554', FJ: '242', SB: '090', VU: '548', WS: '882', TO: '776', KI: '296', FM: '583',
  MH: '584', PW: '585', NR: '520', TV: '798', IS: '352', SE: '752', FI: '246', DK: '208', NL: '528', BE: '056',
  LU: '442', MC: '492', AD: '020', LI: '438', SM: '674', MT: '470', EE: '233', LV: '428', LT: '440', MD: '498',
  SI: '705', BA: '070', RS: '688', ME: '499', AL: '008', MK: '807', CY: '196', GE: '268', AM: '051', KZ: '398',
  UZ: '860', TM: '795', KG: '417', TJ: '762', IN: '356', NP: '524', BT: '064', BD: '050', LK: '144', MV: '462',
  MN: '496', CN: '156', KR: '410', JP: '392', TH: '764', LA: '418', KH: '116', VN: '704', MY: '458', SG: '702',
  BN: '096', ID: '360', TL: '626', PH: '608', MA: '504', DZ: '012', EG: '818', SN: '686', GM: '270', GN: '324',
  SL: '694', LR: '430', CI: '384', GH: '288', TG: '768', BJ: '204', CV: '132', CM: '120', GQ: '226', GA: '266',
  CG: '178', ST: '678', AO: '024', ER: '232', DJ: '262', TZ: '834', MZ: '508', MW: '454', ZM: '894', ZW: '716',
  MG: '450', KM: '174', MU: '480', SC: '690', NA: '516', BW: '072', ZA: '710', LS: '426', SZ: '748',
}

/** The shape of a monitored nation, when the 1:110m data has one (microstates and tiny islands do not). */
export function countryShape(iso2: string | null): CountryShape | null {
  const id = iso2 === null ? undefined : ISO_NUMERIC[iso2]
  if (id === undefined) return null
  return COUNTRIES.features.find((f) => String(f.id) === id) ?? null
}
