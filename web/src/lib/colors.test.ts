import { describe, expect, it } from 'vitest'
import { GRADIENT_STOPS, TIER_COLORS, classifyTier, dealScore, dropColor, scoreColor, withAlpha } from './colors'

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

describe('deal score and tiers', () => {
  it('maps drop_pct to deal_score with clamp_pct 40', () => {
    expect(dealScore(40)).toBe(100)
    expect(dealScore(0)).toBe(50)
    expect(dealScore(-40)).toBe(0)
    expect(dealScore(55)).toBe(100)
    expect(dealScore(-73.2)).toBe(0)
    expect(dealScore(27.3)).toBe(84.1)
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

  it('dropColor composes dealScore and scoreColor', () => {
    expect(dropColor(0)).toBe('#FBBF24')
    expect(dropColor(40)).toBe('#00E676')
  })

  it('withAlpha produces rgba()', () => {
    expect(withAlpha('#22D3EE', 0.5)).toBe('rgba(34,211,238,0.5)')
  })
})
