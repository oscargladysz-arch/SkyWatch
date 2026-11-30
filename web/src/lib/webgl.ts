/** WebGL capability probe, run before the (large) globe chunk is requested. */
let cached: boolean | null = null

export function hasWebGL(): boolean {
  if (cached !== null) return cached
  try {
    if (typeof window === 'undefined' || typeof document === 'undefined') return (cached = false)
    if (!('WebGLRenderingContext' in window)) return (cached = false)
    const canvas = document.createElement('canvas')
    const ctx = canvas.getContext('webgl2') ?? canvas.getContext('webgl')
    cached = Boolean(ctx)
    // Free the probe context right away; the globe creates its own.
    if (ctx && 'getExtension' in ctx) ctx.getExtension('WEBGL_lose_context')?.loseContext()
  } catch {
    cached = false
  }
  return cached
}

/** Test hook. */
export function resetWebGLProbe(): void {
  cached = null
}
