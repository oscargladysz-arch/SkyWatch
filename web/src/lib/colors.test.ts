import { describe, expect, it } from 'vitest'
import { GRADIENT_STOPS, TIER_COLORS, classifyTier, dealScore, round1, scoreColor, withAlpha } from './colors'

describe('scoreColor (TS twin of skywatch/colors.py, ARCHITECTURE.md §7.4)', () => {
  // Golden values both implementations must match.
  const GOLDEN: Array<[number, string]> = [
    [20, '#F35F41'],
    [25, '#F6713F'],
    [40, '#FBA233'],
    [43.75, '#FBAD2E'],
    [56.25, '#CFD32D'],
    [68.75, '#7FE353'],
    [70, '#78E259'],
    [87.5, '#1EE37A'],
  ]
  it.each(GOLDEN)('score %d -> %s', (score, hex) => {
    expect(scoreColor(score)).toBe(hex)
  })

  it('hits every gradient stop exactly', () => {
    for (const [s, c] of GRADIENT_STOPS) expect(scoreColor(s)).toBe(c)
  })

  it('tier centres equal the tier colors', () => {
    expect(scoreColor(12.5)).toBe(TIER_COLORS.OVERPRICED)
    expect(scoreColor(34.375)).toBe(TIER_COLORS.ABOVE_AVG)
    expect(scoreColor(50)).toBe(TIER_COLORS.TYPICAL)
    expect(scoreColor(62.5)).toBe(TIER_COLORS.GOOD_DEAL)
    expect(scoreColor(78.125)).toBe(TIER_COLORS.GREAT_DEAL)
    expect(scoreColor(93.75)).toBe(TIER_COLORS.STEAL)
  })

  it('clamps out-of-range scores and returns uppercase #RRGGBB', () => {
    expect(scoreColor(-10)).toBe('#EF4444')
    expect(scoreColor(250)).toBe('#00E676')
    for (let s = 0; s <= 100; s += 0.5) expect(scoreColor(s)).toMatch(/^#[0-9A-F]{6}$/)
  })
})

describe('round1 (twin of skywatch.scoring.round_half_up)', () => {
  it('rounds half away from zero', () => {
    expect(round1(0.25)).toBe(0.3)
    expect(round1(-0.25)).toBe(-0.3)
    expect(round1(82.75)).toBe(82.8)
    expect(round1(12.34)).toBe(12.3)
    expect(round1(-12.35)).toBe(-12.4)
  })

  it('rounds the shortest decimal string, not the binary value', () => {
    // 0.15, 1.45 and 2.675 are stored just below the half; Decimal(repr(x)) still rounds them up.
    expect(round1(0.15)).toBe(0.2)
    expect(round1(1.45)).toBe(1.5)
    expect(round1(1.005)).toBe(1)
    expect(round1(99.95)).toBe(100)
  })

  it('keeps whole numbers, zero and tiny values', () => {
    expect(round1(50)).toBe(50)
    expect(round1(0)).toBe(0)
    expect(round1(1e-7)).toBe(0)
    expect(round1(-1e-7)).toBe(-0)
    expect(round1(-0.04)).toBe(-0)
    expect(round1(1e21)).toBe(1e21)
  })
})

describe('deal score and tiers', () => {
  it('maps drop_pct to deal_score with clamp_pct 40', () => {
    expect(dealScore(40)).toBe(100)
    expect(dealScore(0)).toBe(50)
    expect(dealScore(-40)).toBe(0)
    expect(dealScore(55)).toBe(100)
    expect(dealScore(-73.2)).toBe(0)
    expect(dealScore(27.3)).toBe(84.1)
    // The worked example of §7.4: 50 + 26.2 * 1.25 = 82.75, rounded half up.
    expect(dealScore(26.2)).toBe(82.8)
    expect(scoreColor(dealScore(26.2))).toBe('#34E07D')
  })

  it('rounds the exact ties up where the float form lands just below them', () => {
    const cases: Array<[number, number]> = [
      [-38.2, 2.3],
      [-36.2, 4.8],
      [-34.2, 7.3],
      [-32.2, 9.8],
      [-18.6, 26.8],
      [-16.6, 29.3],
    ]
    expect(cases.map(([drop]) => dealScore(drop))).toEqual(cases.map(([, score]) => score))
  })

  it('equals the exact decimal formula for every one-decimal drop from -100 to 100', () => {
    // Exact rational reference, in the order of skywatch.scoring.deal_score: with drop = k / 10 and clamp = c / 10,
    // ten times the raw score is (500 * c + 500 * k) / c; clamp it to 0..1000, then round half up.
    const exact = (k: bigint, c: bigint): number => {
      const n = 500n * c + 500n * k
      if (n <= 0n) return 0
      if (n >= 1000n * c) return 100
      return Number((2n * n + c) / (2n * c)) / 10
    }
    const mismatches: string[] = []
    for (const clamp of [40, 40.5, 25]) {
      for (let k = -1000; k <= 1000; k++) {
        const drop = Number((k / 10).toFixed(1))
        const want = exact(BigInt(k), BigInt(Math.round(clamp * 10)))
        if (dealScore(drop, clamp) !== want) mismatches.push(`${drop} at ${clamp}: ${dealScore(drop, clamp)} != ${want}`)
      }
    }
    expect(mismatches).toEqual([])
  })

  it('classifies on the rounded drop_pct, thresholds applied in order', () => {
    expect(classifyTier(30)).toBe('STEAL')
    expect(classifyTier(29.9)).toBe('GREAT_DEAL')
    expect(classifyTier(15)).toBe('GREAT_DEAL')
    expect(classifyTier(14.9)).toBe('GOOD_DEAL')
    expect(classifyTier(5)).toBe('GOOD_DEAL')
    expect(classifyTier(4.9)).toBe('TYPICAL')
    expect(classifyTier(-4.9)).toBe('TYPICAL')
    expect(classifyTier(-5)).toBe('ABOVE_AVG')
    expect(classifyTier(-19.9)).toBe('ABOVE_AVG')
    expect(classifyTier(-20)).toBe('OVERPRICED')
  })

  it('withAlpha produces rgba()', () => {
    expect(withAlpha('#22D3EE', 0.5)).toBe('rgba(34,211,238,0.5)')
  })
})
