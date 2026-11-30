/**
 * Build-time stand-in for 'h3-js' (aliased in vite.config.ts).
 *
 * three-globe calls h3 only from its hex-bin and hexed-polygon layers. SkyWatch draws
 * neither (arcs, points, rings and one outline polygon only), so the ~550 KB Emscripten
 * build is dead weight in the lazy globe chunk. Reaching these functions means a layer
 * started using h3; the error is caught by the globe's ErrorBoundary.
 */
function unavailable(name: string): never {
  throw new Error(`h3-js ${name} is not bundled in SkyWatch (hex layers are unused)`)
}

export const latLngToCell = (): never => unavailable('latLngToCell')
export const cellToLatLng = (): never => unavailable('cellToLatLng')
export const cellToBoundary = (): never => unavailable('cellToBoundary')
export const polygonToCells = (): never => unavailable('polygonToCells')
