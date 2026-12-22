/**
 * jsdom stand-in for react-globe.gl (no WebGL in tests). It records the latest props so
 * tests can assert what the globe would draw, and renders a plain marker element.
 */
import { type Ref, useEffect, useImperativeHandle } from 'react'

export const lastGlobePropsRef: { current: Record<string, unknown> | null } = { current: null }
/** Where the camera was sent last. */
export const lastViewRef: { current: unknown } = { current: null }
/** The canvas of the globe: tests send it the events of the graphics card. */
export const globeCanvas = document.createElement('canvas')

const count = (value: unknown): number => (Array.isArray(value) ? value.length : 0)

export default function GlobeMock(props: Record<string, unknown> & { ref?: Ref<unknown>; onGlobeReady?: () => void }) {
  const { ref, onGlobeReady } = props
  useImperativeHandle(
    ref,
    () => ({
      controls: () => ({}),
      pointOfView: (view: unknown) => void (lastViewRef.current = view),
      renderer: () => ({ domElement: globeCanvas }),
    }),
    [],
  )
  useEffect(() => onGlobeReady?.(), [onGlobeReady])
  // Recorded after commit (RTL's render flushes effects before returning).
  useEffect(() => {
    lastGlobePropsRef.current = props
  })
  return (
    <div
      data-testid="globe-mock"
      data-arcs={count(props.arcsData)}
      data-points={count(props.pointsData)}
      data-rings={count(props.ringsData)}
    />
  )
}
