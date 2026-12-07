/* Web Push handlers, pulled into the Workbox-generated service worker via
 * workbox.importScripts (vite.config.ts). Plain JS on purpose: it is copied
 * verbatim from public/ and has no build step.
 *
 * Payload (server/push_notify.py build_payload): {title, body, url, tag, ts}
 * url is always a same-origin path such as "/?tab=risk" or "/?research=SMH".
 */

self.addEventListener('push', (event) => {
  let d = {}
  try {
    d = event.data ? event.data.json() : {}
  } catch {
    d = { body: event.data ? event.data.text() : '' }
  }
  const title = d.title || 'FinancialReview'
  const opts = {
    body: d.body || '',
    icon: '/pwa-192.png',
    data: { url: typeof d.url === 'string' ? d.url : '/' },
    timestamp: d.ts ? d.ts * 1000 : Date.now(),
  }
  if (d.tag) {
    opts.tag = d.tag
    opts.renotify = true
  }
  event.waitUntil(self.registration.showNotification(title, opts))
})

self.addEventListener('notificationclick', (event) => {
  event.notification.close()
  let target = new URL('/', self.location.origin)
  try {
    const u = new URL((event.notification.data && event.notification.data.url) || '/', self.location.origin)
    if (u.origin === self.location.origin) target = u
  } catch { /* keep "/" */ }

  event.waitUntil((async () => {
    const wins = await self.clients.matchAll({ type: 'window', includeUncontrolled: true })
    for (const c of wins) {
      if (new URL(c.url).origin !== self.location.origin) continue
      try {
        await c.focus()
        if ('navigate' in c) {
          await c.navigate(target.href)
          return
        }
      } catch { /* fall through to openWindow */ }
    }
    await self.clients.openWindow(target.href)
  })())
})

// The push service rotated/expired the subscription: re-subscribe with the
// same VAPID key and tell the server, so alerts keep arriving.
self.addEventListener('pushsubscriptionchange', (event) => {
  event.waitUntil((async () => {
    try {
      const old = event.oldSubscription
      const key = old && old.options && old.options.applicationServerKey
      const sub = event.newSubscription ||
        (key ? await self.registration.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: key }) : null)
      if (old) {
        await fetch('/api/push/unsubscribe', {
          method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ endpoint: old.endpoint }),
        })
      }
      if (sub) {
        await fetch('/api/push/subscribe', {
          method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(sub.toJSON()),
        })
      }
    } catch { /* next app open re-syncs from Settings */ }
  })())
})
