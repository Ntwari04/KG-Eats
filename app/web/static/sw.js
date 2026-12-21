/* Kigali Eats service worker: shows phone notifications (web push) and opens the page a notification is about.
   It caches nothing: every page still comes from the server, so prices and order steps are always current. */
self.addEventListener('install', function () { self.skipWaiting(); });
self.addEventListener('activate', function (event) { event.waitUntil(self.clients.claim()); });

self.addEventListener('push', function (event) {
  var note = {};
  try { note = event.data ? event.data.json() : {}; } catch (e) { note = {}; }
  var url = typeof note.url === 'string' && note.url.indexOf('/app/') === 0 ? note.url : '/app/';
  event.waitUntil(self.registration.showNotification(note.title || 'Kigali Eats', {
    body: note.body || '',
    tag: note.tag || undefined,
    icon: '/app/static/icon-192.png',
    badge: '/app/static/icon-192.png',
    data: { url: url }
  }));
});

self.addEventListener('notificationclick', function (event) {
  event.notification.close();
  var url = (event.notification.data && event.notification.data.url) || '/app/';
  event.waitUntil(self.clients.matchAll({ type: 'window', includeUncontrolled: true }).then(function (list) {
    for (var i = 0; i < list.length; i++) {
      if (new URL(list[i].url).pathname === url && 'focus' in list[i]) { return list[i].focus(); }
    }
    return self.clients.openWindow(url);
  }));
});
