import { render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { useState } from 'react'
import { describe, expect, it, vi } from 'vitest'
import { warmupTitle } from '../lib/deals'
import { loadSummary } from '../test/fixtures'
import { Choice, HealthIcon, Switch, Verdict } from './ui'

const { arcs } = loadSummary().globe
const verified = arcs.find((a) => a.status === 'VERIFIED' && a.scores.drop_pct! >= 1)!
const warming = { ...arcs.find((a) => a.status === 'WARMING_UP')!, sample_days: 2 }

describe('the verdict on a price', () => {
  it('says how far a trip is below usual on its deal color, with ink as the text color', () => {
    render(<Verdict trip={verified} requiredDays={7} />)
    const chip = screen.getByText(`${Math.round(verified.scores.drop_pct!)}% below usual`)
    expect(chip).toHaveStyle({ backgroundColor: verified.scores.color! })
    expect(chip.style.color).toBe('')
    expect(chip.title).toMatch(/usual/)
  })

  it('leaves out the last word where the room is small', () => {
    render(<Verdict trip={verified} requiredDays={7} short />)
    expect(screen.getByText(`${Math.round(verified.scores.drop_pct!)}% below`)).toBeInTheDocument()
  })

  it('counts the days of a trip that is warming up, in words and as a meter with one bar per day', () => {
    const { container } = render(<Verdict trip={warming} requiredDays={7} />)
    const text = screen.getByText('2 of 7 days')
    expect(text.closest('[title]')).toHaveAttribute('title', warmupTitle(7))
    const bars = [...container.querySelectorAll('svg path')].map((p) => p.getAttribute('d')!.match(/M/g)!.length)
    expect(bars).toEqual([2, 5])
  })

  it('says that there is no price', () => {
    render(<Verdict trip={null} requiredDays={7} />)
    expect(screen.getByText('No price')).toBeInTheDocument()
  })
})

describe('the health icon', () => {
  it('has another shape for each status, not only another color', () => {
    const shapes = (['HEALTHY', 'DEGRADED', 'ERROR', null] as const).map((status) => {
      const { container, unmount } = render(<HealthIcon status={status} />)
      const svg = container.querySelector('svg')!
      expect(svg).toHaveAttribute('aria-hidden', 'true')
      const shape = `${svg.firstElementChild!.tagName} ${svg.childElementCount}`
      unmount()
      return shape
    })
    expect(new Set(shapes).size).toBe(4)
  })
})

describe('controls', () => {
  it('offers one of a few choices as a group of radio buttons', async () => {
    const user = userEvent.setup()
    function Harness() {
      const [value, setValue] = useState<'a' | 'b'>('a')
      return <Choice label="Color shows" value={value} options={[{ value: 'a', label: 'Deal score' }, { value: 'b', label: 'Preview score', title: 'Why' }]} onChange={setValue} />
    }
    render(<Harness />)
    const group = within(screen.getByRole('group', { name: 'Color shows' }))
    expect(group.getByRole('radio', { name: 'Deal score' })).toBeChecked()
    await user.click(group.getByRole('radio', { name: 'Preview score' }))
    expect(group.getByRole('radio', { name: 'Preview score' })).toBeChecked()
    expect(group.getByText('Preview score').closest('label')).toHaveAttribute('title', 'Why')
  })

  it('switches on and off, and not at all while disabled', async () => {
    const user = userEvent.setup()
    const onChange = vi.fn<(on: boolean) => void>()
    const { rerender } = render(<Switch label="Auto-rotate" checked={false} onChange={onChange} />)
    await user.click(screen.getByRole('switch', { name: 'Auto-rotate', checked: false }))
    expect(onChange).toHaveBeenCalledExactlyOnceWith(true)
    rerender(<Switch label="Auto-rotate" checked={false} onChange={onChange} disabled />)
    await user.click(screen.getByRole('switch', { name: 'Auto-rotate' }))
    expect(onChange).toHaveBeenCalledOnce()
  })
})
