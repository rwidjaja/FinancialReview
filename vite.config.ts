import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'
import tailwindcss from '@tailwindcss/vite'
import { visualizer } from 'rollup-plugin-visualizer'
import { VitePWA } from 'vite-plugin-pwa'

// Bundle treemap is opt-in (ANALYZE=1 npm run build) so headless builds never
// try to open a browser.
const analyze = process.env.ANALYZE === '1'

// Shared by `vite` (dev) and `vite preview` (--prod).
const serverShared = {
  port: 3000,
  host: '0.0.0.0',
  // Tailscale Serve (HTTPS) proxies under the MagicDNS name
  allowedHosts: ['.ts.net'],
  proxy: {
    '/api': {
      target: 'http://localhost:8501',
      changeOrigin: true,
    },
  },
}

export default defineConfig({
  plugins: [
    react(),
    tailwindcss(),
    VitePWA({
      registerType: 'autoUpdate',
      includeAssets: ['favicon.svg', 'apple-touch-icon.png'],
      manifest: {
        name: 'FinancialReview',
        short_name: 'Finance',
        description: 'Self-hosted retirement and portfolio dashboard',
        display: 'standalone',
        start_url: '/',
        scope: '/',
        theme_color: '#FCF6F4',      // --as-warm-white (default light ground)
        background_color: '#FCF6F4',
        icons: [
          { src: 'pwa-192.png', sizes: '192x192', type: 'image/png' },
          { src: 'pwa-512.png', sizes: '512x512', type: 'image/png' },
          { src: 'pwa-maskable-512.png', sizes: '512x512', type: 'image/png', purpose: 'maskable' },
        ],
      },
      workbox: {
        globPatterns: ['**/*.{js,css,html,svg,png,woff,woff2,ico}'],
        // Headroom over the 2 MiB default (largest chunk today is ~750 kB, so not strictly needed).
        maximumFileSizeToCacheInBytes: 4 * 1024 * 1024,
        // Live financial data: never serve /api from the SW or from the navigate fallback.
        navigateFallback: 'index.html',
        navigateFallbackDenylist: [/^\/api\//],
        runtimeCaching: [
          { urlPattern: ({ url }) => url.pathname.startsWith('/api/'), handler: 'NetworkOnly' },
        ],
        cleanupOutdatedCaches: true,
        // Web Push handlers (push / notificationclick / pushsubscriptionchange)
        // live in public/push-sw.js and are pulled into the generated SW, so
        // precaching, the /api NetworkOnly route and autoUpdate stay Workbox-generated.
        importScripts: ['push-sw.js'],
      },
    }),
    ...(analyze
      ? [visualizer({
          filename: 'dist/stats.html',
          open: true,
          gzipSize: true,
          brotliSize: true,
          template: 'treemap',
        })]
      : []),
  ],
  server: serverShared,
  preview: serverShared,
})
