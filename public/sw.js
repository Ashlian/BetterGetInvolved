// KnightLyfe service worker: shows push notifications and opens the right page when one is tapped.
// There is deliberately no fetch handler, so nothing is cached and every page load is live.

self.addEventListener('install', () => self.skipWaiting());
self.addEventListener('activate', event => event.waitUntil(self.clients.claim()));

self.addEventListener('push', event => {
  let data = {};
  try {
    data = event.data ? event.data.json() : {};
  } catch {
    data = {};
  }
  const url = typeof data.url === 'string' && data.url.startsWith('/') && !data.url.startsWith('//') ? data.url : '/inbox';
  const work = [self.registration.showNotification(data.title || 'KnightLyfe', {
    body: data.body || '',
    tag: data.tag || undefined,
    // Same chat or thread: replace the old notification, but still alert for the new one.
    renotify: Boolean(data.tag),
    icon: '/icons/icon-192.png',
    badge: '/icons/badge-96.png',
    data: {url},
  })];
  // The unread total on the app icon, where the browser supports it (installed apps).
  const badges = self.navigator;
  if (typeof data.badge === 'number' && badges && 'setAppBadge' in badges) {
    work.push((data.badge > 0 ? badges.setAppBadge(data.badge) : badges.clearAppBadge()).catch(() => undefined));
  }
  event.waitUntil(Promise.all(work));
});

self.addEventListener('notificationclick', event => {
  event.notification.close();
  const url = new URL((event.notification.data && event.notification.data.url) || '/inbox', self.location.origin).href;
  event.waitUntil((async () => {
    const windows = await self.clients.matchAll({type: 'window', includeUncontrolled: true});
    const open = windows.find(client => new URL(client.url).origin === self.location.origin);
    if (open) {
      await open.focus();
      if ('navigate' in open) {
        try {
          await open.navigate(url);
          return;
        } catch {
          // A window this worker doesn't control can't be navigated; open a new one instead.
        }
      }
    }
    await self.clients.openWindow(url);
  })());
});
