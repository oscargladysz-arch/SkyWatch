import { render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { expect, it, vi } from 'vitest'
import { activeTripTypes } from '../../lib/deals'
import type { TripFilter } from '../../lib/globeData'
import { loadSummary } from '../../test/fixtures'
import { TripTypeBar } from './TripTypeBar'

const summary = loadSummary()
const tripTypes = activeTripTypes(summary.calendar)
const { points } = summary.globe
const cities = (trip: string) => points.filter((p) => (p.eligible as string[]).includes(trip)).length

it('offers all trips and each open trip type with its reach and its number of cities', async () => {
  const onChange = vi.fn<(trip: TripFilter) => void>()
  render(<TripTypeBar value="all" tripTypes={tripTypes} points={points} onChange={onChange} />)
  const bar = within(screen.getByRole('group', { name: 'Trip type' }))
  expect(bar.getAllByRole('radio').map((r) => r.closest('label')!.textContent)).toEqual([
    'All tripsthe best trip per city',
    `Long weekendup to 6 h, ${cities('long_weekend')} cities`,
    `Break, 8+ daysup to 10 h, ${cities('break_8')} cities`,
    `Break, 11+ daysup to 24 h, ${cities('break_11')} cities`,
  ])
  expect(bar.getByRole('radio', { name: /^All trips/ })).toBeChecked()
  await userEvent.click(bar.getByRole('radio', { name: /^Break, 8\+ days/ }))
  expect(onChange).toHaveBeenCalledExactlyOnceWith('break_8')
})

it('gives a type without a limit no hours, and counts one city as one', () => {
  const open = [{ ...tripTypes[0], max_travel_minutes: null }]
  render(<TripTypeBar value="all" tripTypes={open} points={points.filter((p) => p.iso2 === 'IS')} onChange={() => {}} />)
  expect(screen.getByRole('radio', { name: /^Long weekend/ }).closest('label')).toHaveTextContent(/^Long weekend1 city$/)
})
