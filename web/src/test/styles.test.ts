import { readFileSync, readdirSync } from 'node:fs'
import { join } from 'node:path'
import { describe, expect, it } from 'vitest'
import { GLOBE_COLORS } from '../features/globe/texture'
import { GRADIENT_STOPS, WARMING_COLOR } from '../lib/colors'
import { HEALTH_COLOR } from '../lib/status'
import { WEB_ROOT } from './fixtures'

const read = (...path: string[]) => readFileSync(join(WEB_ROOT, ...path), 'utf8')
const css = read('src', 'index.css')

/** The value of a color token of index.css. */
function token(name: string): string {
  const match = new RegExp(`--color-${name}: (#[0-9a-f]{6});`, 'i').exec(css)
  if (!match) throw new Error(`index.css has no color ${name}`)
  return match[1]
}

/** Contrast of two colors by WCAG 2.2. */
function contrast(a: string, b: string): number {
  const luminance = (hex: string) => {
    const [r, g, bl] = [1, 3, 5].map((i) => {
      const c = parseInt(hex.slice(i, i + 2), 16) / 255
      return c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4
    })
    return 0.2126 * r + 0.7152 * g + 0.0722 * bl
  }
  const [hi, lo] = [luminance(a), luminance(b)].sort((x, y) => y - x)
  return (hi + 0.05) / (lo + 0.05)
}

describe('the look of the page', () => {
  it('keeps hidden text inside the part that scrolls, so that it does not make the page longer', () => {
    const files = readdirSync(join(WEB_ROOT, 'src'), { recursive: true, encoding: 'utf8' }).filter((f) => f.endsWith('.tsx') && !f.endsWith('.test.tsx'))
    const scrolling = files.flatMap((f) => [...read('src', f).matchAll(/className="([^"]*\boverflow-(?:y-)?auto\b[^"]*)"/g)].map((m) => `${f}: ${m[1]}`))
    expect(scrolling.length).toBeGreaterThan(3)
    expect(scrolling.filter((s) => !/\brelative\b/.test(s))).toEqual([])
    expect(css).toMatch(/\.map-area \{\s+position: relative;/)
  })

  it('uses one typeface, B612, from the site itself', () => {
    const fonts = [...read('src', 'main.tsx').matchAll(/@fontsource\/([\w-]+)/g)].map((m) => m[1])
    expect(new Set(fonts)).toEqual(new Set(['b612']))
    expect(css).not.toMatch(/https?:|font-mono|monospace/)
    expect(read('index.html')).not.toMatch(/https?:/)
  })

  it('paints the globe in the colors of the range map', () => {
    const { long_weekend: near, break_8: mid, break_11: far, route } = GLOBE_COLORS
    expect([near, mid, far, route].map((c) => c.toLowerCase())).toEqual(['near', 'mid', 'far', 'route-map'].map(token))
  })

  it('is a light page for the browser too', () => {
    expect(css).toContain('color-scheme: light')
    expect(read('index.html')).toContain('<meta name="color-scheme" content="light" />')
    expect(read('index.html')).toContain(`<meta name="theme-color" content="${token('cloud')}" />`)
  })

  /** The pairs of a text or mark and its surface with less contrast than `least`. */
  const tooFaint = (marks: readonly string[], surfaces: readonly string[], least: number) =>
    surfaces.flatMap((surface) => marks.filter((mark) => contrast(mark, surface) < least).map((mark) => `${mark} on ${surface}`))
  const WATERS = ['near', 'mid', 'far'].map(token)

  it('has readable text on every surface', () => {
    expect(tooFaint(['ink', 'ink-2'].map(token), ['cloud', 'hull', 'foam', 'notice'].map(token), 4.5)).toEqual([])
    expect(tooFaint(['#ffffff'], WATERS, 4.5)).toEqual([])
    expect(tooFaint(['ok', 'caution', 'alert', 'route'].map(token), [token('hull')], 4.5)).toEqual([])
  })

  it('writes in ink on the deal colors and the health icons', () => {
    const colors = [...GRADIENT_STOPS.map(([, color]) => color), WARMING_COLOR, HEALTH_COLOR.HEALTHY, HEALTH_COLOR.DEGRADED, token('rest')]
    expect(tooFaint([token('ink')], colors, 4.5)).toEqual([])
  })

  it('shows the focus, what is selected and the lines of a chart against what is behind them', () => {
    expect(tooFaint([token('route')], ['cloud', 'hull'].map(token), 3)).toEqual([])
    expect(tooFaint([token('route-map')], WATERS, 3)).toEqual([])
    expect(tooFaint(['typical', 'slow'].map(token), [token('hull')], 3)).toEqual([])
  })
})
