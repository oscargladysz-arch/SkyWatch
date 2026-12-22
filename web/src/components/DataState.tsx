/**
 * The calm full-panel states of the data layer (ARCHITECTURE.md §10.1): loading, no data yet,
 * data being upgraded, and a load error. Each one centers itself in its container; the app shell
 * passes a page height through `className`, a panel gives its own height.
 */
import { AlertTriangle, Clock3, LoaderCircle, RefreshCw, RotateCw } from 'lucide-react'
import type { ReactNode } from 'react'
import { cx } from '../lib/status'

const NO_DATA_TEXT =
  'SkyWatch has not published any prices here yet. The first scrape writes them. This page checks again every 10 minutes.'
const UPGRADE_TEXT =
  'The data here is in an older format than this dashboard reads. The next scrape writes it in the new format. This page checks again every 10 minutes.'

interface StateAction {
  label: string
  onClick: () => void
}

interface StatePanelProps {
  title: string
  text?: ReactNode
  action?: StateAction
  /** "alert" marks a failure (announced at once); "calm" a state the next scrape resolves. */
  tone?: 'calm' | 'alert'
  icon?: ReactNode
  className?: string
}

/** A titled state with an optional text and one button; the building block of the states below. */
export function StatePanel({ title, text, action, tone = 'calm', icon, className }: StatePanelProps) {
  return (
    <div className={cx('grid h-full place-items-center p-6', className)}>
      <div
        role={tone === 'alert' ? 'alert' : 'status'}
        className={cx(
          'w-full max-w-md space-y-3 rounded-md border bg-panel p-5 text-xs text-ink-2',
          tone === 'alert' ? 'border-alert/40' : 'border-line',
        )}
      >
        <h2 className="flex items-center gap-2 text-sm font-bold text-ink">
          {icon}
          {title}
        </h2>
        {text !== undefined && <p>{text}</p>}
        {action && (
          <button
            type="button"
            onClick={action.onClick}
            className="inline-flex items-center gap-1.5 rounded border border-line-strong px-2 py-1 text-ink hover:border-ink-3"
          >
            <RotateCw aria-hidden className="size-3.5" /> {action.label}
          </button>
        )}
      </div>
    </div>
  )
}

/** "Loading SkyWatch…", "Loading Iceland…". */
export function Loading({ label, className }: { label: string; className?: string }) {
  return (
    <div className={cx('grid h-full place-items-center p-6 text-xs text-ink-2', className)}>
      <p role="status" className="inline-flex items-center gap-2">
        <LoaderCircle aria-hidden className="size-4 animate-spin text-ink-3" /> {label}
      </p>
    </div>
  )
}

/** `summary.json` answered 404: nothing was published yet. */
export function NoDataYet({ onCheck, className }: { onCheck: () => void; className?: string }) {
  return (
    <StatePanel
      title="No data yet"
      text={NO_DATA_TEXT}
      action={{ label: 'Check now', onClick: onCheck }}
      icon={<Clock3 aria-hidden className="size-4 text-ink-3" />}
      className={className}
    />
  )
}

/** A bundle has another `schema_version`: nothing of it is rendered. */
export function Upgrading({ onCheck, className }: { onCheck: () => void; className?: string }) {
  return (
    <StatePanel
      title="Data is being upgraded"
      text={UPGRADE_TEXT}
      action={{ label: 'Check now', onClick: onCheck }}
      icon={<RefreshCw aria-hidden className="size-4 text-ink-3" />}
      className={className}
    />
  )
}

/** Any other failure: the title of the situation, the error text and "Try again". */
export function LoadError({
  title,
  error,
  onRetry,
  className,
}: {
  title: string
  error?: string
  onRetry: () => void
  className?: string
}) {
  return (
    <StatePanel
      title={title}
      text={error}
      action={{ label: 'Try again', onClick: onRetry }}
      tone="alert"
      icon={<AlertTriangle aria-hidden className="size-4 text-alert" />}
      className={className}
    />
  )
}
