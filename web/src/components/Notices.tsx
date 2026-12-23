/** Bands above and below the header: data that is not live, and a refresh that failed (ARCHITECTURE.md §10.1). */
import type { ReactNode } from 'react'
import type { DataError } from '../lib/data'
import type { Mode } from '../types/bundles'

const NOT_LIVE: Record<Exclude<Mode, 'live'>, { lead: string; text: string }> = {
  demo: {
    lead: 'Demo data.',
    text: 'Synthetic fares, baselines and run history for exercising the dashboard. None of these prices are real.',
  },
  mock: {
    lead: 'Mock data.',
    text: 'Bundles produced by the offline mock API. Prices and telemetry are simulated, not live fares.',
  },
}

/** Always there while the bundles are not live. It cannot be closed. */
export function DemoBanner({ mode }: { mode: Mode }) {
  if (mode === 'live') return null
  const { lead, text } = NOT_LIVE[mode]
  return (
    <p role="note" className="bg-notice px-4 py-2 text-xs md:px-6 md:py-3.5">
      <b>{lead}</b> {text}
    </p>
  )
}

function Notice({ text, children }: { text: string; children: ReactNode }) {
  return (
    <div className="flex min-h-11 flex-wrap items-center gap-x-4 gap-y-1 border-b border-line bg-foam px-4 py-1.5 text-xs md:px-6">
      <span role="status">{text}</span>
      {children}
    </div>
  )
}

/** A refresh after a good load failed: the old data stays on screen. */
export function RefreshNotice({ error, onRefresh }: { error: DataError; onRefresh: () => void }) {
  if (error.kind === 'upgrade') {
    return (
      <Notice text="The data format changed. Reload the page.">
        <button type="button" onClick={() => window.location.reload()} className="btn btn-sm">
          Reload
        </button>
      </Notice>
    )
  }
  return (
    <Notice text="Refresh failed; showing the previous data.">
      <button type="button" onClick={onRefresh} className="btn btn-sm">
        Refresh
      </button>
    </Notice>
  )
}
