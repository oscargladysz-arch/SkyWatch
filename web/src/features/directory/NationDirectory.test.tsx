import { render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { useState } from 'react'
import { describe, expect, it } from 'vitest'
import { loadSummary, masterIsoCodes } from '../../test/fixtures'
import { DEFAULT_QUERY, type DirectoryQuery } from '../../lib/directory'
import { NationDirectory } from './NationDirectory'

const summary = loadSummary()

function Harness({ selectedIso = null }: { selectedIso?: string | null }) {
  const [query, setQuery] = useState<DirectoryQuery>(DEFAULT_QUERY)
  return (
    <NationDirectory
      nations={summary.nations}
      points={summary.globe.points}
      requiredDays={summary.settings.min_baseline_days}
      query={query}
      onQueryChange={setQuery}
      selectedIso={selectedIso}
    />
  )
}

const rows = () => screen.queryAllByTestId(/^nation-row-[A-Z]{2}$/)

describe('NationDirectory', () => {
  it('renders all 167 nations from summary.json, zero omissions', () => {
    render(<Harness />)
    const rendered = rows()
    expect(summary.nations).toHaveLength(167)
    expect(rendered).toHaveLength(167)

    const isoCodes = rendered.map((r) => r.getAttribute('data-iso2'))
    expect(new Set(isoCodes).size).toBe(167)
    // Every ISO in the canonical master list has exactly one row.
    for (const iso of masterIsoCodes()) {
      const row = screen.getByTestId(`nation-row-${iso}`)
      expect(within(row).getByText(iso)).toBeInTheDocument()
    }
    expect(screen.getByText('167 nations')).toBeInTheDocument()
  })

  it('shows name, city count, cheapest fare, best origin and a status pill on each row', () => {
    render(<Harness />)
    for (const n of summary.nations) {
      const row = screen.getByTestId(`nation-row-${n.iso2}`)
      expect(within(row).getByText(n.name)).toBeInTheDocument()
      expect(within(row).getByText(`${n.city_count} ${n.city_count === 1 ? 'city' : 'cities'}`)).toBeInTheDocument()
      expect(within(row).queryByTitle('Best origin airport')?.textContent ?? null).toBe(n.best_origin)
      const link = within(row).getByRole('link')
      expect(link).toHaveAttribute('href', `#nation/${n.iso2}`)
      expect(within(row).queryAllByText('No Data')).toHaveLength(n.coverage === 'NO_DATA' ? 1 : 0)
      expect(within(row).queryAllByText(/^Warming Up \d+\/\d+d$/)).toHaveLength(n.coverage === 'WARMING_UP' ? 1 : 0)
    }
  })

  it('filters instantly by search (diacritics-insensitive, matches cities) and restores on clear', async () => {
    const user = userEvent.setup()
    render(<Harness />)
    const search = screen.getByRole('searchbox', { name: /search nations/i })

    await user.type(search, 'cote')
    expect(rows().map((r) => r.dataset.iso2)).toEqual(['CI'])

    await user.clear(search)
    const city = summary.globe.points.find((p) => p.iso2 === 'JP')?.city_name ?? 'Tokyo'
    await user.type(search, city)
    expect(rows().map((r) => r.dataset.iso2)).toContain('JP')

    await user.clear(search)
    await user.type(search, 'no such nation zz')
    expect(rows()).toHaveLength(0)
    await user.click(screen.getByRole('button', { name: 'Clear filters' }))
    expect(rows()).toHaveLength(167)
  })

  it('filters by region and status and sorts alphabetically', async () => {
    const user = userEvent.setup()
    render(<Harness />)
    await user.selectOptions(screen.getByRole('combobox', { name: 'Region' }), 'Caribbean')
    const caribbean = summary.nations.filter((n) => n.region === 'Caribbean')
    expect(rows()).toHaveLength(caribbean.length)

    await user.selectOptions(screen.getByRole('combobox', { name: 'Region' }), 'all')
    await user.selectOptions(screen.getByRole('combobox', { name: 'Status' }), 'no-data')
    expect(rows()).toHaveLength(summary.stats.nations_no_data)

    await user.selectOptions(screen.getByRole('combobox', { name: 'Status' }), 'all')
    await user.selectOptions(screen.getByRole('combobox', { name: 'Sort' }), 'alpha')
    const byIso = new Map(summary.nations.map((n) => [n.iso2, n.name]))
    const names = rows().map((r) => byIso.get(r.dataset.iso2 ?? '') ?? '')
    expect(names).toHaveLength(167)
    expect(names).toEqual([...names].sort((a, b) => a.localeCompare(b, 'en')))
  })

  it('marks the selected nation and supports arrow-key navigation', async () => {
    const user = userEvent.setup()
    render(<Harness selectedIso="MC" />)
    const selected = within(screen.getByTestId('nation-row-MC')).getByRole('link')
    expect(selected).toHaveAttribute('aria-current', 'true')
    expect(selected).toHaveAttribute('tabindex', '0')

    selected.focus()
    await user.keyboard('{ArrowDown}')
    expect(document.activeElement).not.toBe(selected)
    expect(document.activeElement?.getAttribute('href')).toMatch(/^#nation\/[A-Z]{2}$/)
    await user.keyboard('{Home}')
    expect(document.activeElement).toBe(within(rows()[0]).getByRole('link'))
  })
})
