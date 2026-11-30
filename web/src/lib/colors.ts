/**
 * Deal colors: discrete tier colors + continuous green -> yellow -> red gradient.
 * TypeScript twin of skywatch/colors.py (ARCHITECTURE.md §7.4). Both MUST produce
 * identical uppercase hex for the same deal_score; see colors.test.ts golden values.
 *
 * Interpolation is linear in sRGB between stops; each channel = floor(a + (b - a) * t + 0.5).
 */
import type { DealTier } from '../types/bundles'

export const TIER_COLORS: Readonly<Record<DealTier, string>> = {
  STEAL: '#00E676',
  GREAT_DEAL: '#4ADE80',
  GOOD_DEAL: '#A3E635',
  TYPICAL: '#FBBF24',
  ABOVE_AVG: '#FB923C',
  OVERPRICED: '#EF4444',
}

/** Muted color for WARMING_UP routes (strict mode). */
export const WARMING_COLOR = '#22D3EE'
/** Slate for routes / nations without any current fare. */
export const NO_DATA_COLOR = '#475569'

/** (deal_score, hex). Stops sit at tier midpoints so tier centres match tier colors exactly. */
export const GRADIENT_STOPS: ReadonlyArray<readonly [number, string]> = [
  [0.0, '#EF4444'],
  [12.5, '#EF4444'], // drop -30%   OVERPRICED centre
  [34.375, '#FB923C'], // drop -12.5% ABOVE_AVG centre
  [50.0, '#FBBF24'], // drop 0%     TYPICAL centre (at median)
  [62.5, '#A3E635'], // drop +10%   GOOD_DEAL centre
  [78.125, '#4ADE80'], // drop +22.5% GREAT_DEAL centre
  [93.75, '#00E676'], // drop +35%   STEAL
  [100.0, '#00E676'],
]

/** deal_score = 100 at >= +40% drop, 0 at <= -40% (settings.scoring.clamp_pct). */
export const CLAMP_PCT = 40

/** Ordered tier thresholds (§7.4), applied top to bottom on the 1-dp rounded drop_pct. */
export const TIER_ORDER: readonly DealTier[] = [
  'STEAL',
  'GREAT_DEAL',
  'GOOD_DEAL',
  'TYPICAL',
  'ABOVE_AVG',
  'OVERPRICED',
]

export const TIER_LABELS: Readonly<Record<DealTier, string>> = {
  STEAL: 'Steal',
  GREAT_DEAL: 'Great deal',
  GOOD_DEAL: 'Good deal',
  TYPICAL: 'Typical',
  ABOVE_AVG: 'Above average',
  OVERPRICED: 'Overpriced',
}

/** Tiers counted as "deals" (stats.deals_count, directory "Deals Only"). */
export const DEAL_TIERS: ReadonlySet<DealTier> = new Set<DealTier>(['STEAL', 'GREAT_DEAL', 'GOOD_DEAL'])

function hexToRgb(hex: string): [number, number, number] {
  const h = hex.replace(/^#/, '')
  return [parseInt(h.slice(0, 2), 16), parseInt(h.slice(2, 4), 16), parseInt(h.slice(4, 6), 16)]
}

function roundHalfUp(x: number): number {
  return Math.floor(x + 0.5)
}

function toHex2(n: number): string {
  return n.toString(16).toUpperCase().padStart(2, '0')
}

/** Continuous gradient color for a 0..100 score (values outside are clamped). Uppercase '#RRGGBB'. */
export function scoreColor(dealScore: number): string {
  const s = Math.min(100, Math.max(0, Number(dealScore)))
  for (let i = 0; i < GRADIENT_STOPS.length - 1; i++) {
    const [s0, c0] = GRADIENT_STOPS[i]
    const [s1, c1] = GRADIENT_STOPS[i + 1]
    if (s <= s1) {
      const t = s1 === s0 ? 0 : (s - s0) / (s1 - s0)
      const [r0, g0, b0] = hexToRgb(c0)
      const [r1, g1, b1] = hexToRgb(c1)
      const r = roundHalfUp(r0 + (r1 - r0) * t)
      const g = roundHalfUp(g0 + (g1 - g0) * t)
      const b = roundHalfUp(b0 + (b1 - b0) * t)
      return `#${toHex2(r)}${toHex2(g)}${toHex2(b)}`
    }
  }
  return GRADIENT_STOPS[GRADIENT_STOPS.length - 1][1]
}

/**
 * Python's round(x, 1) for display-safe values. Python rounds half-to-even on the
 * exact binary value; scaling by 10 and checking the exact half reproduces that for
 * the 1-dp scores used here.
 */
export function round1(x: number): number {
  const scaled = x * 10
  const floor = Math.floor(scaled)
  const diff = scaled - floor
  let r: number
  if (diff > 0.5) r = floor + 1
  else if (diff < 0.5) r = floor
  else r = floor % 2 === 0 ? floor : floor + 1
  return r / 10
}

/** deal_score = round(clamp(50 + drop_pct * 50 / clamp_pct, 0, 100), 1) (§7.4). */
export function dealScore(dropPct: number, clampPct: number = CLAMP_PCT): number {
  return round1(Math.min(100, Math.max(0, 50 + (dropPct * 50) / clampPct)))
}

/** Tier for a (1-dp rounded) drop_pct (§7.4 thresholds, applied in order). */
export function classifyTier(dropPct: number): DealTier {
  if (dropPct >= 30) return 'STEAL'
  if (dropPct >= 15) return 'GREAT_DEAL'
  if (dropPct >= 5) return 'GOOD_DEAL'
  if (dropPct > -5) return 'TYPICAL'
  if (dropPct > -20) return 'ABOVE_AVG'
  return 'OVERPRICED'
}

/** Gradient color for a drop percentage (convenience: dealScore -> scoreColor). */
export function dropColor(dropPct: number, clampPct: number = CLAMP_PCT): string {
  return scoreColor(dealScore(dropPct, clampPct))
}

/** '#RRGGBB' + alpha -> 'rgba(r,g,b,a)'; used for globe arcs and muted states. */
export function withAlpha(hex: string, alpha: number): string {
  const [r, g, b] = hexToRgb(hex)
  return `rgba(${r},${g},${b},${alpha})`
}
