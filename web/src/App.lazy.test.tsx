import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, expect, it, vi } from 'vitest'
import App from './App'
import { reloadPage } from './lib/page'
import { loadSummary, loadTelemetry } from './test/fixtures'

vi.mock('./lib/page', () => ({ reloadPage: vi.fn<() => void>() }))
vi.mock('./features/telemetry/TelemetryView', () => {
  throw new Error('Failed to fetch dynamically imported module')
})

afterEach(() => vi.unstubAllGlobals())

it('keeps the page when the code of the telemetry view cannot be loaded, and loads it again on request', async () => {
  const files: Record<string, unknown> = { 'summary.json': loadSummary(), 'telemetry.json': loadTelemetry() }
  vi.stubGlobal('fetch', async (input: RequestInfo | URL) => {
    const name = Object.keys(files).find((n) => String(input).includes(n))
    return { ok: name !== undefined, status: name ? 200 : 404, json: async () => files[name ?? ''] } as unknown as Response
  })
  vi.spyOn(console, 'error').mockImplementation(() => {})
  render(<App />)
  await userEvent.click(await screen.findByRole('link', { name: 'Telemetry & Health' }))
  expect(await screen.findByRole('alert', undefined, { timeout: 3000 })).toHaveTextContent('Could not load Telemetry & Health')
  expect(screen.getByRole('navigation', { name: 'Views' })).toBeInTheDocument()
  await userEvent.click(screen.getByRole('button', { name: 'Try again' }))
  expect(reloadPage).toHaveBeenCalledOnce()
})
