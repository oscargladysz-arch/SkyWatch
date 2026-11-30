/// <reference types="vitest/config" />
import { fileURLToPath } from 'node:url'
import tailwindcss from '@tailwindcss/vite'
import react from '@vitejs/plugin-react'
import { defineConfig } from 'vite'

const webgpuStub = fileURLToPath(new URL('./src/features/globe/webgpu-stub.ts', import.meta.url))
const h3Stub = fileURLToPath(new URL('./src/features/globe/h3-stub.ts', import.meta.url))
const webRoot = fileURLToPath(new URL('.', import.meta.url))

// https://vite.dev/config/
export default defineConfig({
  // Relative base: the built site works under any GitHub Pages repo path.
  base: './',
  plugins: [react(), tailwindcss()],
  resolve: {
    // three-globe / three-render-objects import the WebGPU renderer + TSL and h3-js
    // statically but only use them for GPU heatmaps, opt-in WebGPU rendering and the
    // hex layers, none of which SkyWatch draws. The stubs throw if ever reached.
    alias: [
      { find: /^three\/webgpu$/, replacement: webgpuStub },
      { find: /^three\/tsl$/, replacement: webgpuStub },
      { find: /^h3-js$/, replacement: h3Stub },
    ],
  },
  build: {
    target: 'es2023',
    // The 3D globe chunk (three.js + globe.gl + country shapes) is lazy-loaded and
    // legitimately large; the main entry chunk stays small. The limit sits just above
    // the globe chunk so the build only flags unexpected growth.
    chunkSizeWarningLimit: 1300,
  },
  test: {
    environment: 'jsdom',
    // Writes the deterministic test dataset (web/.test-data/); tests never read public/data.
    globalSetup: ['./src/test/globalSetup.ts'],
    setupFiles: ['./src/test/setup.ts'],
    include: ['src/**/*.test.{ts,tsx}'],
    // Dates must render as calendar dates in every timezone; run tests far from UTC.
    env: { TZ: 'Pacific/Honolulu', SKYWATCH_WEB_ROOT: webRoot },
    testTimeout: 30_000,
    css: false,
  },
})
