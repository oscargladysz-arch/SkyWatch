/**
 * Build-time stand-in for 'three/webgpu' and 'three/tsl' (aliased in vite.config.ts).
 *
 * three-globe and three-render-objects import the WebGPU renderer and TSL node system
 * statically, but only use them for GPU heatmaps and the opt-in WebGPU renderer, neither
 * of which SkyWatch uses (WebGL renderer, no heatmaps layer). Stubbing them removes about
 * 1 MB of dead code from the lazy globe chunk. If a future library version reached these
 * paths, the error below is caught by the globe's ErrorBoundary and the fallback shows.
 */
function unavailable(name: string): never {
  throw new Error(`${name} is not bundled in SkyWatch (WebGL-only build)`)
}

export class WebGPURenderer {
  constructor() {
    unavailable('three/webgpu WebGPURenderer')
  }
}

export class StorageInstancedBufferAttribute {
  constructor() {
    unavailable('three/webgpu StorageInstancedBufferAttribute')
  }
}
