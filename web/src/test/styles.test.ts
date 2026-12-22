import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import { expect, it } from 'vitest'
import { WEB_ROOT } from './fixtures'

it('leaves the -webkit- form of backdrop-filter to the build', () => {
  // Written by hand after the standard property, it replaced that one in the production build, and Chrome
  // drew the panels without their blur.
  const css = readFileSync(join(WEB_ROOT, 'src', 'index.css'), 'utf8')
  expect(css).toMatch(/^\s*backdrop-filter: blur/m)
  expect(css).not.toContain('-webkit-backdrop-filter:')
})
