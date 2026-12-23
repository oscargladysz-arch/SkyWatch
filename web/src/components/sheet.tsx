/** The parts of the two pages of text and numbers: the white sheet, its sections, lists of facts and tables. */
import { type ReactNode, useId } from 'react'
import { cx } from '../lib/status'

/** The page itself: one white sheet with its sections below each other. */
export function Sheet({ children, testId }: { children: ReactNode; testId?: string }) {
  return (
    <div data-testid={testId} className="mx-auto flex max-w-[90rem] flex-col gap-8 px-4 pt-6 pb-8 md:gap-11 md:px-12 md:pt-10 md:pb-14">
      {children}
    </div>
  )
}

export function Section({ title, children, className }: { title: string; children: ReactNode; className?: string }) {
  const id = useId()
  return (
    <section aria-labelledby={id} className={cx('flex min-w-0 flex-col gap-3', className)}>
      <h3 id={id} className="text-lg font-bold">
        {title}
      </h3>
      {children}
    </section>
  )
}

/** Names and their values, one per line. */
export function Facts({ facts }: { facts: ReadonlyArray<{ name: string; value: ReactNode; title?: string }> }) {
  return (
    <dl className="flex flex-col">
      {facts.map(({ name, value, title }) => (
        <div key={name} className="flex justify-between gap-4 border-b border-line py-1.75">
          <dt className="shrink-0 text-ink-2 max-sm:shrink">{name}</dt>
          <dd title={title} className="min-w-0 text-right font-bold wrap-break-word">
            {value}
          </dd>
        </div>
      ))}
    </dl>
  )
}

export interface Column {
  label: string
  /** Left out on a phone. */
  wide?: boolean
}
export interface Row {
  id: string
  /** The first cell names the row. */
  cells: ReadonlyArray<ReactNode | { text: string; title: string }>
}

const isTitled = (cell: Row['cells'][number]): cell is { text: string; title: string } => typeof cell === 'object' && cell !== null && 'text' in cell

/** A table whose first column names the row; the other columns stand on the right. */
export function Table({ caption, columns, rows, className }: { caption: string; columns: readonly Column[]; rows: readonly Row[]; className?: string }) {
  const place = (i: number) => cx(i === 0 ? 'text-left' : 'pl-3 text-right whitespace-nowrap', columns[i].wide && 'max-sm:hidden')
  return (
    <table className={cx('w-full border-collapse', className)}>
      <caption className="sr-only">{caption}</caption>
      <thead>
        <tr className="h-8 border-b border-ink text-xs text-ink-2">
          {columns.map(({ label }, i) => (
            <th key={label} scope="col" className={cx('font-normal', place(i))}>
              {label}
            </th>
          ))}
        </tr>
      </thead>
      <tbody>
        {rows.map(({ id, cells }) => (
          <tr key={id} className="h-10 border-b border-line">
            {cells.map((cell, i) => {
              const [content, title] = isTitled(cell) ? [cell.text, cell.title] : [cell, undefined]
              return i === 0 ? (
                <th key={columns[i].label} scope="row" title={title} className={cx('py-1.5 font-bold', place(i))}>
                  {content}
                </th>
              ) : (
                <td key={columns[i].label} title={title} className={cx('py-1.5', place(i))}>
                  {content}
                </td>
              )
            })}
          </tr>
        ))}
      </tbody>
    </table>
  )
}
