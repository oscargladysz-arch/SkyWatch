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

/** Muted color for warming-up trips. */
export const WARMING_COLOR = '#22D3EE'
/** Slate for trips and nations without a current price. */
export const NO_DATA_COLOR = '#475569'

/** (deal_score, hex). Stops sit at tier midpoints so tier centres match tier colors exactly. */
export const GRADIENT_STOPS: ReadonlyArray<readonly [number, string]> = [
  [0.0, '#EF4444'],
  [12.5, '#EF4444'], // drop -30%   OVERPRICED centre
  [34.375, '#FB923C'], // drop -12.5% ABOVE_AVG centre
  [50.0, '#FBBF24'], // drop 0%     TYPICAL centre (at the usual price)
  [62.5, '#A3E635'], // drop +10%   GOOD_DEAL centre
  [78.125, '#4ADE80'], // drop +22.5% GREAT_DEAL centre
  [93.75, '#00E676'], // drop +35%   STEAL
  [100.0, '#00E676'],
]

/** deal_score = 100 at >= +40% drop, 0 at <= -40% (settings.scoring.clamp_pct). */
export const CLAMP_PCT = 40

export const TIER_LABELS: Readonly<Record<DealTier, string>> = {
  STEAL: 'Steal',
  GREAT_DEAL: 'Great deal',
  GOOD_DEAL: 'Good deal',
  TYPICAL: 'Typical',
  ABOVE_AVG: 'Above average',
  OVERPRICED: 'Overpriced',
}

/** Tiers counted as deals (stats.deals_count, the directory's "Deals only"). */
export const DEAL_TIERS: ReadonlySet<DealTier> = new Set<DealTier>(['STEAL', 'GREAT_DEAL', 'GOOD_DEAL'])

function hexToRgb(hex: string): [number, number, number] {
  const h = hex.replace(/^#/, '')
  return [parseInt(h.slice(0, 2), 16), parseInt(h.slice(2, 4), 16), parseInt(h.slice(4, 6), 16)]
}

function roundChannel(x: number): number {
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
      const r = roundChannel(r0 + (r1 - r0) * t)
      const g = roundChannel(g0 + (g1 - g0) * t)
      const b = roundChannel(b0 + (b1 - b0) * t)
      return `#${toHex2(r)}${toHex2(g)}${toHex2(b)}`
    }
  }
  return GRADIENT_STOPS[GRADIENT_STOPS.length - 1][1]
}

/**
 * Round half away from zero to `digits` decimals on the shortest decimal string of x (String(x)), as
 * skywatch.scoring.round_half_up does on repr(x). The binary value of 0.15 lies just below the half,
 * and this still gives 0.2, like Python's Decimal.
 */
function roundHalfUp(x: number, digits: number): number {
  if (!Number.isFinite(x) || x === 0) return x
  const [mantissa, exponent = '0'] = String(Math.abs(x)).split('e')
  const [whole, fraction = ''] = mantissa.split('.')
  const all = whole + fraction
  const keep = whole.length + Number(exponent) + digits
  if (keep < 0) return x < 0 ? -0 : 0
  const kept = BigInt(all.slice(0, keep).padEnd(keep, '0') || '0') + (all.charAt(keep) >= '5' ? 1n : 0n)
  const scaled = kept.toString().padStart(digits + 1, '0')
  const value = Number(`${scaled.slice(0, scaled.length - digits)}.${scaled.slice(scaled.length - digits)}`)
  return x < 0 ? -value : value
}

/** Round half away from zero to one decimal (skywatch.scoring.round_half_up): 0.25 gives 0.3, -0.25 gives -0.3. */
export function round1(x: number): number {
  return roundHalfUp(x, 1)
}

/**
 * deal_score = round(clamp(50 + drop_pct * 50 / clamp_pct, 0, 100), 1) (§7.4) for a drop_pct with one decimal (§9.4).
 * It computes in integer tenths, as skywatch.scoring.deal_score computes on exact decimals: the float form lands just
 * below the tie for some drops (-38.2 gives 2.2499...), where the exact value 2.25 rounds up to 2.3.
 */
export function dealScore(dropPct: number, clampPct: number = CLAMP_PCT): number {
  const k = Math.round(dropPct * 10)
  const c = Math.round(clampPct * 10)
  const tenths = Math.floor((1000 * c + 1000 * k + c) / (2 * c))
  return Math.min(1000, Math.max(0, tenths)) / 10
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

/** '#RRGGBB' + alpha -> 'rgba(r,g,b,a)'; used for globe arcs and muted states. */
export function withAlpha(hex: string, alpha: number): string {
  const [r, g, b] = hexToRgb(hex)
  return `rgba(${r},${g},${b},${alpha})`
}
