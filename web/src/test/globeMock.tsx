/**
 * jsdom stand-in for react-globe.gl (no WebGL in tests). It records the latest props so
 * tests can assert what the globe would draw, and renders a plain marker element.
 */
import { useEffect } from 'react'

export const lastGlobePropsRef: { current: Record<string, unknown> | null } = { current: null }

export default function GlobeMock(props: Record<string, unknown>) {
  // Recorded after commit (RTL's render flushes effects before returning).
  useEffect(() => {
    lastGlobePropsRef.current = props
  })
  const arcs = Array.isArray(props.arcsData) ? props.arcsData.length : 0
  const points = Array.isArray(props.pointsData) ? props.pointsData.length : 0
  return <div data-testid="globe-mock" data-arcs={arcs} data-points={points} />
}
