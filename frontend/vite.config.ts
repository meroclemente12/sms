import { defineConfig } from 'vite'
import type { Plugin } from 'vite'
import react from '@vitejs/plugin-react'

declare const process: { env: Record<string, string | undefined> }

// Cloudflare Pages sets CF_PAGES=1. Without VITE_API_URL the built app would call
// http://localhost:8000, so stop the build there instead of shipping a broken site.
if (process.env.CF_PAGES && !process.env.VITE_API_URL) {
  throw new Error('Set VITE_API_URL (the Render API address) in the Cloudflare Pages settings')
}

/**
 * Offline mode: writes sw.js, a service worker that keeps a copy of the built app (every
 * file of this build) so the front desk can open it with no internet. Each build gets
 * its own copy; the old one is dropped once the new one is ready.
 */
function offlineApp(): Plugin {
  return {
    name: 'banahaw-offline-app',
    apply: 'build',
    generateBundle(_options, bundle) {
      const files = Object.keys(bundle).filter((f) => !f.endsWith('.map'))
      const version = files
        .filter((f) => f.startsWith('assets/'))
        .sort()
        .join('|')
      let hash = 0
      for (let i = 0; i < version.length; i++) hash = (hash * 31 + version.charCodeAt(i)) | 0
      const assets = ['/', ...files.map((f) => `/${f}`)]
      this.emitFile({
        type: 'asset',
        fileName: 'sw.js',
        source: SW.replace('__VERSION__', (hash >>> 0).toString(36)).replace('__ASSETS__', JSON.stringify(assets)),
      })
    },
  }
}

const SW = `// Generated at build time (vite.config.ts). Keeps the app itself available offline.
const CACHE = 'banahaw-app-__VERSION__'
const ASSETS = __ASSETS__

self.addEventListener('install', (event) => {
  event.waitUntil(caches.open(CACHE).then((c) => c.addAll(ASSETS)).then(() => self.skipWaiting()))
})

self.addEventListener('activate', (event) => {
  event.waitUntil(
    caches
      .keys()
      .then((keys) => Promise.all(keys.filter((k) => k.startsWith('banahaw-app-') && k !== CACHE).map((k) => caches.delete(k))))
      .then(() => self.clients.claim()),
  )
})

self.addEventListener('fetch', (event) => {
  const req = event.request
  const url = new URL(req.url)
  // Only the app's own files; calls to the API are left to the app.
  if (req.method !== 'GET' || url.origin !== self.location.origin) return
  if (req.mode === 'navigate') {
    // A page: the newest from the network, or the saved app when offline.
    event.respondWith(fetch(req).catch(() => caches.match('/', { cacheName: CACHE, ignoreVary: true }).then((r) => r || Response.error())))
    return
  }
  event.respondWith(
    caches.match(req, { cacheName: CACHE, ignoreVary: true, ignoreSearch: true }).then(
      (hit) =>
        hit ||
        fetch(req).then((res) => {
          if (res.ok && url.pathname.startsWith('/assets/')) {
            const copy = res.clone()
            caches.open(CACHE).then((c) => c.put(req, copy))
          }
          return res
        }),
    ),
  )
})
`

// https://vite.dev/config/
export default defineConfig({
  plugins: [react(), offlineApp()],
})
