// Couchside — push notifications ("X is ready to watch", "New episode of Y"). Sent by the API (api/couchside/notify.py).
self.addEventListener('install', () => self.skipWaiting())
self.addEventListener('activate', e => e.waitUntil(self.clients.claim()))

self.addEventListener('push', e => {
  let d = {}
  try { d = e.data ? e.data.json() : {} } catch { d = { body: e.data && e.data.text() } }
  e.waitUntil(self.registration.showNotification(d.title || 'Couchside', {
    body: d.body || '',
    icon: '/icon-192.png',
    badge: '/icon-192.png',
    image: d.imageUrl || undefined,
    tag: d.ref || d.key || undefined,
    data: { url: d.url || '/' },
  }))
})

self.addEventListener('notificationclick', e => {
  e.notification.close()
  const url = (e.notification.data && e.notification.data.url) || '/'
  e.waitUntil(self.clients.matchAll({ type: 'window', includeUncontrolled: true }).then(list => {
    for (const c of list) {
      if ('focus' in c) { if ('navigate' in c) c.navigate(url); return c.focus() }
    }
    return self.clients.openWindow(url)
  }))
})
