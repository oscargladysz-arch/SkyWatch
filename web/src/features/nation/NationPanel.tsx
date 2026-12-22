import { X } from 'lucide-react'
import { useEffect, useRef } from 'react'
import type { NationSummary, SummaryBundle, TelemetryDoc } from '../../types/bundles'
import { LoadError, Loading, StatePanel, Upgrading } from '../../components/DataState'
import { type DataError, useNationBundle } from '../../lib/data'
import { useNow, usePrefersReducedMotion } from '../../lib/hooks'
import { scrapesPerRound } from '../../lib/schedule'
import { NationDetail } from './NationDetail'

/** Ages of prices ("checked 3 days ago") count from a clock that ticks once a minute. */
const CLOCK_MS = 60_000

interface NationPanelProps {
  iso2: string
  focusedCity: string | null
  summary: SummaryBundle
  /** The newest telemetry, as the status strip shows it; null without one. */
  telemetry: TelemetryDoc | null
  onClose: () => void
  onToggleCity: (code: string) => void
}

/** What the panel shows in place of the cities while the nation file loads or after it failed (§10.1). */
function NationFileState({ nation, error, onRetry }: { nation: NationSummary; error: DataError | null; onRetry: () => void }) {
  if (error === null) return <Loading label={`Loading ${nation.name}…`} />
  if (error.kind === 'missing') return <StatePanel title={`There is no data file for ${nation.name} yet.`} />
  if (error.kind === 'upgrade') return <Upgrading onCheck={onRetry} />
  return <LoadError title={`Could not load ${nation.name}.`} error={error.message} onRetry={onRetry} />
}

export function NationPanel({ iso2, focusedCity, summary, telemetry, onClose, onToggleCity }: NationPanelProps) {
  const nation = summary.nations.find((n) => n.iso2 === iso2) ?? null
  const { bundle, error, retry } = useNationBundle(nation ? iso2 : null, summary.generated_at)
  const nowMs = useNow(CLOCK_MS)
  const scrapes = scrapesPerRound(summary.stats.trips_total, summary.settings.searches_per_scrape, telemetry?.lookups ?? null)
  const headingRef = useRef<HTMLHeadingElement>(null)
  const scrollRef = useRef<HTMLDivElement>(null)
  const reducedMotion = usePrefersReducedMotion()

  // New nation: start at the top and move keyboard focus to its heading.
  useEffect(() => {
    if (scrollRef.current) scrollRef.current.scrollTop = 0
    headingRef.current?.focus({ preventScroll: true })
  }, [iso2])

  // A city focused from the globe scrolls its card into view.
  useEffect(() => {
    if (!focusedCity || !bundle) return
    const el = scrollRef.current?.querySelector(`[data-city="${focusedCity}"]`)
    el?.scrollIntoView({ block: 'nearest', behavior: reducedMotion ? 'auto' : 'smooth' })
  }, [focusedCity, bundle, reducedMotion])

  return (
    <aside aria-label={nation ? `${nation.name} details` : 'Nation details'} className="relative flex min-h-0 flex-col">
      <button
        type="button"
        onClick={onClose}
        className="absolute top-2.5 right-2.5 z-10 grid size-8 place-items-center rounded border border-line text-ink-2 hover:border-line-strong hover:text-ink"
        aria-label="Close nation details (Esc)"
      >
        <X aria-hidden className="size-4" />
      </button>
      <div ref={scrollRef} className="min-h-0 flex-1 overflow-y-auto overscroll-contain">
        {nation ? (
          <NationDetail
            nation={nation}
            bundle={bundle}
            calendar={summary.calendar}
            settings={summary.settings}
            scrapes={scrapes}
            nowMs={nowMs}
            focusedCity={focusedCity}
            onToggleCity={onToggleCity}
            headingRef={headingRef}
            status={<NationFileState nation={nation} error={error} onRetry={retry} />}
          />
        ) : (
          <div className="px-4 py-6 text-xs text-ink-2">
            <h2 ref={headingRef} tabIndex={-1} className="mb-1 text-sm font-bold text-ink outline-none">
              Unknown nation code
            </h2>
            <p>
              No watched nation has the code <span className="num text-ink">{iso2}</span>. Pick one from the directory.
            </p>
          </div>
        )}
      </div>
    </aside>
  )
}
