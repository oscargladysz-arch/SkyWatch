import '@testing-library/jest-dom/vitest'
import { cleanup } from '@testing-library/react'
import { afterEach, vi } from 'vitest'

// WebGL never exists in jsdom: every test file gets the recording mock instead of three.js.
vi.mock('react-globe.gl', () => import('./globeMock'))

afterEach(() => {
  cleanup()
  window.localStorage.clear()
  window.history.replaceState(null, '', '/')
})

// jsdom lacks these browser APIs; minimal, inert versions keep components on their real paths.
if (typeof window.ResizeObserver === 'undefined') {
  class ResizeObserverStub {
    observe() {}
    unobserve() {}
    disconnect() {}
  }
  window.ResizeObserver = ResizeObserverStub as unknown as typeof ResizeObserver
  globalThis.ResizeObserver = window.ResizeObserver
}

// jsdom's canvas is unimplemented and logs an error on use; report "no 2D context" quietly.
HTMLCanvasElement.prototype.getContext = (() => null) as unknown as HTMLCanvasElement['getContext']

if (!Element.prototype.scrollIntoView) {
  Element.prototype.scrollIntoView = function scrollIntoView() {}
}
