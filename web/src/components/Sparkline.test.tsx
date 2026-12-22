import { render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import { Sparkline } from './Sparkline'

function draw(values: (number | null)[], { median = 300, current = 280 }: { median?: number | null; current?: number | null } = {}) {
  render(<Sparkline data={{ start: '2026-12-01', values }} median={median} current={current} color="#34d399" subject="Long weekend in Reykjavik" />)
  const svg = screen.getByRole('img')
  const parts = (name: string) => [...svg.querySelectorAll(`[data-part="${name}"]`)]
  return { svg, parts, count: (name: string) => parts(name).length }
}

describe('Sparkline', () => {
  it('shows every day with a price as a dot, also a day without a neighbour', () => {
    const { count, parts } = draw([310, null, null, 295, null, null, null, 280])
    expect(count('seen')).toBe(3)
    // No two days are neighbours, so there is no solid line, only the faint one across the gaps.
    expect(count('steps')).toBe(0)
    expect(parts('trail')[0].getAttribute('d')?.match(/[ML]/g)).toEqual(['M', 'L', 'L', 'L'])
  })

  it('joins neighbouring days with a solid line and leaves the gaps out of it', () => {
    const { count, parts } = draw([310, 300, null, 290, 280])
    expect(count('seen')).toBe(4)
    expect(parts('steps')[0].getAttribute('d')?.match(/M/g)).toHaveLength(2)
  })

  it('ends at the current price on the run day', () => {
    const { parts } = draw([310, null, 295, null], { current: 280 })
    const dot = parts('current')[0]
    const end = parts('trail')[0].getAttribute('d')?.split('L').at(-1)
    expect(end).toBe(`${Number(dot.getAttribute('cx')).toFixed(1)} ${Number(dot.getAttribute('cy')).toFixed(1)}`)
  })

  it('ends at the last earlier price when the trip has none now', () => {
    const { count, parts } = draw([310, 300, null], { current: null })
    expect(count('seen')).toBe(2)
    expect(count('current')).toBe(0)
    expect(parts('trail')[0].getAttribute('d')?.match(/[ML]/g)).toEqual(['M', 'L'])
  })

  it('names the days, the usual price and the current price', () => {
    draw([310, null, 295])
    expect(screen.getByRole('img', { name: 'Long weekend in Reykjavik: daily lowest price over 3 days, usually $300, now $280' })).toBeInTheDocument()
  })

  it.each([
    ['no day', null],
    ['only one day', { start: '2026-12-01', values: [null, 280] }],
  ])('says so when %s has a price', (_, data) => {
    render(<Sparkline data={data} median={null} current={280} color="#34d399" subject="Long weekend in Reykjavik" />)
    expect(screen.getByText('No price history yet')).toBeInTheDocument()
    expect(screen.queryByRole('img')).toBeNull()
  })
})
