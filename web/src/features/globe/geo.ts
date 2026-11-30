/**
 * Globe geometry (lazy globe chunk only): bundled Natural Earth country shapes from
 * world-atlas, drawn at runtime into an equirectangular texture. No external textures.
 */
import { feature, mesh } from 'topojson-client'
import type { GeometryCollection, Topology } from 'topojson-specification'
import countries110m from 'world-atlas/countries-110m.json'

type Position = number[]
interface PolygonGeometry {
  type: 'Polygon'
  coordinates: Position[][]
}
interface MultiPolygonGeometry {
  type: 'MultiPolygon'
  coordinates: Position[][][]
}
type AreaGeometry = PolygonGeometry | MultiPolygonGeometry

export interface CountryFeature {
  type: 'Feature'
  id?: string | number
  properties: { name?: string } | null
  geometry: AreaGeometry
}

const topology = countries110m as unknown as Topology
const countriesObject = topology.objects.countries as GeometryCollection

let cachedFeatures: CountryFeature[] | null = null

/** All 110m country features (GeoJSON), parsed once. */
export function countryFeatures(): CountryFeature[] {
  if (!cachedFeatures) {
    const fc = feature(topology, countriesObject) as unknown as { features: CountryFeature[] }
    cachedFeatures = fc.features.filter((f) => f.geometry && (f.geometry.type === 'Polygon' || f.geometry.type === 'MultiPolygon'))
  }
  return cachedFeatures
}

/** ISO 3166-1 alpha-2 -> numeric (world-atlas feature ids), for the 167 monitored nations. */
export const ISO_NUMERIC: Readonly<Record<string, string>> = {
  AR: '032', BO: '068', BR: '076', CL: '152', CO: '170', EC: '218', GY: '328', PY: '600', PE: '604', SR: '740',
  UY: '858', VE: '862', BZ: '084', GT: '320', HN: '340', SV: '222', NI: '558', PA: '591', CU: '192', JM: '388',
  HT: '332', AG: '028', BB: '052', DM: '212', GD: '308', KN: '659', LC: '662', VC: '670', TT: '780', AU: '036',
  NZ: '554', PG: '598', FJ: '242', SB: '090', VU: '548', WS: '882', TO: '776', KI: '296', FM: '583', MH: '584',
  PW: '585', NR: '520', TV: '798', IS: '352', SE: '752', FI: '246', DK: '208', NL: '528', BE: '056', LU: '442',
  MC: '492', AD: '020', LI: '438', SM: '674', MT: '470', EE: '233', LV: '428', LT: '440', BY: '112', UA: '804',
  MD: '498', RU: '643', SI: '705', BA: '070', RS: '688', ME: '499', AL: '008', MK: '807', CY: '196', GE: '268',
  AM: '051', AZ: '031', SY: '760', LB: '422', IL: '376', JO: '400', IQ: '368', IR: '364', KW: '414', BH: '048',
  QA: '634', AE: '784', OM: '512', YE: '887', SA: '682', KZ: '398', UZ: '860', TM: '795', KG: '417', TJ: '762',
  AF: '004', PK: '586', IN: '356', NP: '524', BT: '064', BD: '050', LK: '144', MV: '462', MN: '496', CN: '156',
  KP: '408', KR: '410', JP: '392', MM: '104', TH: '764', LA: '418', KH: '116', VN: '704', MY: '458', SG: '702',
  BN: '096', ID: '360', TL: '626', PH: '608', MA: '504', DZ: '012', LY: '434', EG: '818', SD: '729', MR: '478',
  ML: '466', NE: '562', SN: '686', GM: '270', GW: '624', GN: '324', SL: '694', LR: '430', CI: '384', BF: '854',
  GH: '288', TG: '768', BJ: '204', NG: '566', CV: '132', TD: '148', CF: '140', CM: '120', GQ: '226', GA: '266',
  CG: '178', CD: '180', ST: '678', AO: '024', SS: '728', ER: '232', ET: '231', DJ: '262', SO: '706', KE: '404',
  UG: '800', RW: '646', BI: '108', TZ: '834', MZ: '508', MW: '454', ZM: '894', ZW: '716', MG: '450', KM: '174',
  MU: '480', SC: '690', NA: '516', BW: '072', ZA: '710', LS: '426', SZ: '748',
}

/** The country shape for a monitored nation, when the 110m dataset has one (microstates and tiny islands do not). */
export function countryShape(iso2: string | null): CountryFeature | null {
  if (!iso2) return null
  const id = ISO_NUMERIC[iso2]
  if (!id) return null
  return countryFeatures().find((f) => String(f.id) === id) ?? null
}

interface Palette {
  ocean: string
  graticule: string
  land: string
  coast: string
  border: string
}

const PALETTE: Palette = {
  ocean: '#070e1a',
  graticule: 'rgba(148,163,184,0.08)',
  land: '#18263e',
  coast: 'rgba(148,163,184,0.55)',
  border: 'rgba(148,163,184,0.22)',
}

type Project = (lon: number, lat: number) => [number, number]

function getContext2d(canvas: HTMLCanvasElement): CanvasRenderingContext2D | null {
  try {
    return canvas.getContext('2d')
  } catch {
    return null // jsdom without a canvas backend
  }
}

/** Trace rings; segments that jump across the antimeridian are lifted, not drawn across the map. */
function traceRings(ctx: CanvasRenderingContext2D, rings: Position[][], project: Project, close: boolean) {
  for (const ring of rings) {
    let prevLon: number | null = null
    ring.forEach(([lon, lat], i) => {
      const [x, y] = project(lon, lat)
      if (i === 0 || (prevLon !== null && Math.abs(lon - prevLon) > 180)) ctx.moveTo(x, y)
      else ctx.lineTo(x, y)
      prevLon = lon
    })
    if (close) ctx.closePath()
  }
}

/**
 * Equirectangular land texture (longitude -180 at the left edge, as three-globe expects):
 * dark ocean, a faint 15° graticule, land masses, hairline coasts and borders.
 */
export function drawGlobeTexture(width = 2048): HTMLCanvasElement | null {
  if (typeof document === 'undefined') return null
  const canvas = document.createElement('canvas')
  const height = width / 2
  canvas.width = width
  canvas.height = height
  const ctx = getContext2d(canvas)
  if (!ctx) return null
  const project: Project = (lon, lat) => [((lon + 180) / 360) * width, ((90 - lat) / 180) * height]

  ctx.fillStyle = PALETTE.ocean
  ctx.fillRect(0, 0, width, height)

  ctx.strokeStyle = PALETTE.graticule
  ctx.lineWidth = 1
  ctx.beginPath()
  for (let lon = -180; lon <= 180; lon += 15) {
    const [x] = project(lon, 0)
    ctx.moveTo(x, 0)
    ctx.lineTo(x, height)
  }
  for (let lat = -75; lat <= 75; lat += 15) {
    const [, y] = project(0, lat)
    ctx.moveTo(0, y)
    ctx.lineTo(width, y)
  }
  ctx.stroke()

  ctx.fillStyle = PALETTE.land
  for (const f of countryFeatures()) {
    ctx.beginPath()
    const polys = f.geometry.type === 'Polygon' ? [f.geometry.coordinates] : f.geometry.coordinates
    for (const rings of polys) traceRings(ctx, rings, project, true)
    ctx.fill('evenodd')
  }

  const drawMesh = (filter: (a: unknown, b: unknown) => boolean, style: string, lineWidth: number) => {
    const m = mesh(topology, countriesObject, filter as never) as unknown as { coordinates: Position[][] }
    ctx.strokeStyle = style
    ctx.lineWidth = lineWidth
    ctx.beginPath()
    traceRings(ctx, m.coordinates, project, false)
    ctx.stroke()
  }
  drawMesh((a, b) => a !== b, PALETTE.border, 0.9)
  drawMesh((a, b) => a === b, PALETTE.coast, 1.3)
  return canvas
}
