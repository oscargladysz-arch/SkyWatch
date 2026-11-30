import { LoaderCircle, RotateCw, X } from 'lucide-react'
import { useEffect, useRef } from 'react'
import type { SummaryBundle } from '../../types/bundles'
import { useNationBundle } from '../../lib/data'
import { usePrefersReducedMotion } from '../../lib/hooks'
import { NationDetail, NationHeader } from './NationDetail'

interface NationPanelProps {
  iso2: string
  focusedCity: string | null
  summary: SummaryBundle
  originNames: Readonly<Record<string, string>>
  onClose: () => void
  onToggleCity: (code: string) => void
}

export function NationPanel({ iso2, focusedCity, summary, originNames, onClose, onToggleCity }: NationPanelProps) {
  const nation = summary.nations.find((n) => n.iso2 === iso2) ?? null
  const { bundle, error, loading, retry } = useNationBundle(nation ? iso2 : null, summary.generated_at)
  const headingRef = useRef<HTMLHeadingElement>(null)
  const scrollRef = useRef<HTMLDivElement>(null)
  const reducedMotion = usePrefersReducedMotion()
  const requiredDays = summary.settings.min_baseline_days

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
        {!nation ? (
          <div className="px-4 py-6 text-xs text-ink-2">
            <h2 ref={headingRef} tabIndex={-1} className="mb-1 text-sm font-bold text-ink outline-none">
              Unknown nation code
            </h2>
            <p>
              No tracked nation has the code <span className="num text-ink">{iso2}</span>. Pick one from the directory.
            </p>
          </div>
        ) : bundle ? (
          <NationDetail
            bundle={bundle}
            originNames={originNames}
            requiredDays={requiredDays}
            focusedCity={focusedCity}
            onToggleCity={onToggleCity}
            headingRef={headingRef}
          />
        ) : (
          <>
            <NationHeader nation={nation} requiredDays={requiredDays} headingRef={headingRef} />
            <div className="px-4 py-6 text-xs text-ink-2" aria-live="polite">
              {error ? (
                <div className="space-y-2">
                  <p>
                    Couldn&apos;t load the city details for {nation.name}: {error.message}.
                  </p>
                  <button
                    type="button"
                    onClick={retry}
                    className="inline-flex items-center gap-1.5 rounded border border-line-strong px-2 py-1 text-ink hover:border-ink-3"
                  >
                    <RotateCw aria-hidden className="size-3.5" /> Try again
                  </button>
                </div>
              ) : loading ? (
                <p className="inline-flex items-center gap-2">
                  <LoaderCircle aria-hidden className="size-4 animate-spin text-ink-3" /> Loading {nation.city_count}{' '}
                  {nation.city_count === 1 ? 'city' : 'cities'}…
                </p>
              ) : null}
            </div>
          </>
        )}
      </div>
    </aside>
  )
}
