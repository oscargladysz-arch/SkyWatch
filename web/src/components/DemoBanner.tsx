import { FlaskConical } from 'lucide-react'
import type { Mode } from '../types/bundles'

const COPY: Record<Exclude<Mode, 'live'>, { label: string; text: string }> = {
  demo: {
    label: 'DEMO DATA',
    text: 'Synthetic fares, baselines and run history for exercising the dashboard. None of these prices are real.',
  },
  mock: {
    label: 'MOCK DATA',
    text: 'Bundles produced by the offline mock API. Prices and telemetry are simulated, not live fares.',
  },
}

/** Persistent banner whenever the bundles are not live (§10). Not dismissible by design. */
export function DemoBanner({ mode }: { mode: Mode }) {
  if (mode === 'live') return null
  const copy = COPY[mode]
  return (
    <div
      role="note"
      aria-label={`${copy.label}: ${copy.text}`}
      className="flex items-center gap-2 border-b border-caution/40 bg-caution/[0.07] px-4 py-1.5 text-2xs text-ink-2"
    >
      <FlaskConical aria-hidden className="size-3.5 shrink-0 text-caution" strokeWidth={2.25} />
      <span className="num shrink-0 font-bold tracking-wide text-caution">{copy.label}</span>
      <span className="min-w-0 truncate">{copy.text}</span>
    </div>
  )
}
