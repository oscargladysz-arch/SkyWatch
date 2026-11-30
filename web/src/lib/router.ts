/**
 * Tiny hash router (ARCHITECTURE.md §10). No server rewrites are needed on GitHub Pages.
 *   #nation/{ISO2}          nation drill-down (also '#/nation/{ISO2}')
 *   #nation/{ISO2}/{CITY}   same, with a city focused (dashboard extension)
 *   #telemetry              Telemetry & Health view (also '#/telemetry')
 *   #globe / anything else  default: globe + directory
 */
import { useCallback, useEffect, useState } from 'react'

export type View = 'globe' | 'telemetry'

export interface Route {
  view: View
  nation: string | null
  city: string | null
}

export const DEFAULT_ROUTE: Route = { view: 'globe', nation: null, city: null }

export function parseHash(hash: string | null | undefined): Route {
  const raw = decodeURIComponent((hash ?? '').replace(/^#/, '')).trim()
  const parts = raw.replace(/^\/+/, '').split('/').filter(Boolean)
  if (parts.length === 0) return DEFAULT_ROUTE
  const head = parts[0].toLowerCase()
  if (head === 'telemetry') return { view: 'telemetry', nation: null, city: null }
  if (head === 'nation' && parts[1] && /^[A-Za-z]{2}$/.test(parts[1])) {
    const city = parts[2] && /^[A-Za-z0-9]{3}$/.test(parts[2]) ? parts[2].toUpperCase() : null
    return { view: 'globe', nation: parts[1].toUpperCase(), city }
  }
  return DEFAULT_ROUTE
}

export function buildHash(route: Route): string {
  if (route.view === 'telemetry') return '#telemetry'
  if (route.nation) return `#nation/${route.nation}${route.city ? `/${route.city}` : ''}`
  return ''
}

export function routesEqual(a: Route, b: Route): boolean {
  return a.view === b.view && a.nation === b.nation && a.city === b.city
}

/** Current route + a navigate() that writes the hash (back/forward keep working). */
export function useHashRoute(): [Route, (next: Route) => void] {
  const [route, setRoute] = useState<Route>(() => parseHash(window.location.hash))

  useEffect(() => {
    const onChange = () => setRoute(parseHash(window.location.hash))
    window.addEventListener('hashchange', onChange)
    return () => window.removeEventListener('hashchange', onChange)
  }, [])

  const navigate = useCallback((next: Route) => {
    const hash = buildHash(next)
    if (hash === '') {
      // Clear the fragment without leaving a dangling '#'.
      window.history.pushState(null, '', window.location.pathname + window.location.search)
      setRoute(DEFAULT_ROUTE)
      return
    }
    if (window.location.hash !== hash) window.location.hash = hash
    else setRoute(parseHash(hash))
  }, [])

  return [route, navigate]
}
