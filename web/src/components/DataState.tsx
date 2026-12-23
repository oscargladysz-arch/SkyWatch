/**
 * The states of the data layer that take the place of the content (ARCHITECTURE.md §10.1): loading, no data yet, data
 * being upgraded, and a load error. Each one centers itself in its container; the app shell passes a page height
 * through `className`, a panel gives its own height.
 */
import type { ReactNode } from 'react'
import { cx } from '../lib/status'
import { Spinner } from './ui'

const NO_DATA_TEXT =
  'SkyWatch has not published any prices here yet. The first scrape writes them. This page checks again every 10 minutes.'
const UPGRADE_TEXT =
  'The data here is in an older format than this dashboard reads. The next scrape writes it in the new format. This page checks again every 10 minutes.'

interface StatePanelProps {
  title: string
  text?: ReactNode
  action?: { label: string; onClick: () => void }
  /** "alert" marks a failure (announced at once); "calm" a state the next scrape resolves. */
  tone?: 'calm' | 'alert'
  className?: string
}

/** A titled state with an optional text and one button; the building block of the states below. */
export function StatePanel({ title, text, action, tone = 'calm', className }: StatePanelProps) {
  return (
    <div className={cx('grid h-full place-items-center p-6', className)}>
      <div
        role={tone === 'alert' ? 'alert' : 'status'}
        className={cx('flex w-full max-w-md flex-col gap-2.5 rounded-md border bg-hull p-5', tone === 'alert' ? 'border-alert' : 'border-line')}
      >
        <h2 className="text-lg font-bold">{title}</h2>
        {text !== undefined && <p>{text}</p>}
        {action && (
          <button type="button" onClick={action.onClick} className="btn self-start">
            {action.label}
          </button>
        )}
      </div>
    </div>
  )
}

/** "Loading SkyWatch…", "Loading Iceland…". */
export function Loading({ label, className }: { label: string; className?: string }) {
  return (
    <div className={cx('grid h-full place-items-center p-6', className)}>
      <p role="status" className="inline-flex items-center gap-2.5">
        <Spinner /> {label}
      </p>
    </div>
  )
}

interface CheckProps {
  onCheck: () => void
  className?: string
}

/** `summary.json` answered 404: nothing was published yet. */
export function NoDataYet({ onCheck, className }: CheckProps) {
  return <StatePanel title="No data yet" text={NO_DATA_TEXT} action={{ label: 'Check now', onClick: onCheck }} className={className} />
}

/** A bundle has another `schema_version`: nothing of it is rendered. */
export function Upgrading({ onCheck, className }: CheckProps) {
  return <StatePanel title="Data is being upgraded" text={UPGRADE_TEXT} action={{ label: 'Check now', onClick: onCheck }} className={className} />
}

/** Any other failure: the title of the situation, the error text and "Try again". */
export function LoadError({ title, error, onRetry, className }: { title: string; error?: string; onRetry: () => void; className?: string }) {
  return <StatePanel title={title} text={error} action={{ label: 'Try again', onClick: onRetry }} tone="alert" className={className} />
}
