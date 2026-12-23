import { act } from '@testing-library/react'
import { vi } from 'vitest'

/** Gives the window a width in px for media queries of the form "(width < 40rem)"; the returned function changes it. */
export function stubWindowWidth(px: number): (px: number) => void {
  let width = px
  const listeners = new Set<() => void>()
  vi.stubGlobal('matchMedia', (query: string) => {
    const limit = /^\(width < (\d+)rem\)$/.exec(query)
    return {
      media: query,
      get matches() {
        return limit !== null && width < Number(limit[1]) * 16
      },
      addEventListener: (_type: string, listener: () => void) => listeners.add(listener),
      removeEventListener: (_type: string, listener: () => void) => listeners.delete(listener),
    }
  })
  return (next) =>
    act(() => {
      width = next
      for (const listener of listeners) listener()
    })
}
