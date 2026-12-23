/** The line under the header: how the newest run went, what it found and how many prices there are (ARCHITECTURE.md §10.4). */
import { ChevronRight } from 'lucide-react'
import type { SummaryBundle, TelemetryDoc } from '../types/bundles'
import type { DataError } from '../lib/data'
import { useMediaQuery, useNow } from '../lib/hooks'
import { cx } from '../lib/status'
import { type StatusText, statusLine } from '../lib/statusLine'
import { HealthIcon } from './ui'

const NARROW = '(width < 64rem)'

interface StatusLineProps {
  summary: SummaryBundle
  telemetry: TelemetryDoc | null
  error: DataError | null
}

/** Up to two sentences, one per line; the end of a sentence shows only where there is room for it. */
function Part({ lead, lines, className }: { lead?: string; lines: readonly StatusText[]; className?: string }) {
  return (
    <p className={cx('min-w-0', className)}>
      {lines.map(({ text, wide }, i) => (
        <span key={text} className={cx('block truncate', i > 0 && 'text-ink-2')}>
          {i === 0 && lead !== undefined && <b>{lead}. </b>}
          {text}
          {wide !== undefined && <span className="max-xl:hidden">{wide}</span>}.
        </span>
      ))}
      {lines.length === 0 && <b>{lead}</b>}
    </p>
  )
}

export function StatusLine({ summary, telemetry, error }: StatusLineProps) {
  const now = useNow(30_000)
  const narrow = useMediaQuery(NARROW)
  const { icon, word, health, searches, prices, short } = statusLine(summary, telemetry, error, now)
  // The link covers the whole line, but its name stays short.
  const link = 'after:absolute after:inset-0 focus-visible:outline-none focus-visible:after:outline-3 focus-visible:after:-outline-offset-3 focus-visible:after:outline-route'
  return (
    <section aria-label="Status" className="relative flex min-h-14 items-center gap-3 border-b border-line bg-hull px-4 py-2 text-xs md:px-6">
      <HealthIcon status={icon} className="size-5.5" />
      {narrow ? (
        <>
          <p className="min-w-0 flex-1">
            <b>{word}.</b> {short}
          </p>
          <a href="#telemetry" aria-label="Open health" className={link}>
            <ChevronRight aria-hidden className="size-4" />
          </a>
        </>
      ) : (
        <>
          <div className="grid min-w-0 flex-1 grid-cols-[1.15fr_1fr_1fr] gap-6">
            <Part lead={word} lines={health} />
            {searches !== null && <Part lines={searches} />}
            <Part lines={prices} />
          </div>
          <a href="#telemetry" className={cx('link shrink-0', link)}>
            Open health
          </a>
        </>
      )}
    </section>
  )
}
