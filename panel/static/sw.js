// The phone app's service worker (served at /sw.js, panel/routes/install.py). It keeps nothing of the panel: the
// queue, the status and the outputs always come from the PC, never from a copy. Only when a page can't be reached at
// all (the PC off, Tailscale down) does it show a page of its own saying so, kept here as it installs.
// A new name when offline.html changes: the new worker keeps the new page, and drops the old.
const CACHE = 'gen-center-offline-2';
const OFFLINE = '/offline';

self.addEventListener('install', event => {
  event.waitUntil(caches.open(CACHE).then(cache => cache.add(new Request(OFFLINE, { cache: 'reload' }))).then(() => self.skipWaiting()));
});

self.addEventListener('activate', event => {
  event.waitUntil(caches.keys()
    .then(names => Promise.all(names.filter(name => name !== CACHE).map(name => caches.delete(name))))
    .then(() => self.clients.claim()));
});

// Pages only: everything else (the API, the event stream, pictures, videos) goes straight to the network, untouched.
self.addEventListener('fetch', event => {
  if (event.request.mode !== 'navigate') return;
  event.respondWith(fetch(event.request).catch(() => caches.match(OFFLINE)));
});

// Notifications (panel/push.py), also with the app closed. Each says what it is (kind), and the live one, sent again
// as the queue moves, keeps its tag: it's updated in place, quietly, rather than added.
// The large icon on the right: a queue, in the icon's colours, on nothing. Without one, Chrome on Android
// puts the first letter of the panel's address there (a grey "J" for jl-desktop), so it's given everywhere.
const ICON = '/static/icons/queue-192.png?v=twin-spark';
const BADGE = '/static/icons/badge-96.png?v=twin-spark';

// A finished set's last picture: fetched here, with the panel's login, and handed over as data, which the
// notification can show whatever the push service or the system's own fetch would be let in to.
async function picture(path) {
  if (!path) return undefined;
  try {
    const response = await fetch(path, { credentials: 'same-origin' });
    if (!response.ok) return undefined;
    const blob = await response.blob();
    return await new Promise(resolve => {
      const reader = new FileReader();
      reader.onload = () => resolve(reader.result);
      reader.onerror = () => resolve(undefined);
      reader.readAsDataURL(blob);
    });
  } catch (e) {
    return undefined;  // Without its picture, it still says what happened
  }
}

async function showPush(data) {
  const tag = data.tag || data.kind || 'gen-center';
  const options = {
    body: data.body || '', tag, badge: BADGE, icon: ICON, timestamp: Date.now(),
    silent: !!data.silent, renotify: !!data.renotify, requireInteraction: !!data.sticky,
    data: { url: data.url || '/', kind: data.kind },
    actions: (data.actions || []).slice(0, 2),
  };
  const image = await picture(data.image);
  if (image) options.image = image;
  return self.registration.showNotification(data.title || 'gen-center', options);
}

self.addEventListener('push', event => {
  let data;
  try { data = event.data ? event.data.json() : {}; } catch (e) { data = { body: event.data ? event.data.text() : '' }; }
  event.waitUntil(showPush(data));
});

// To the panel: the window it has open, brought forward, or a new one.
async function openPanel(url) {
  const pages = await self.clients.matchAll({ type: 'window', includeUncontrolled: true });
  const page = pages.find(client => new URL(client.url).origin === self.location.origin);
  if (!page) return self.clients.openWindow(url);
  await page.focus();
  if (url !== '/' && new URL(page.url).pathname !== url && 'navigate' in page) await page.navigate(url).catch(() => {});
}

self.addEventListener('notificationclick', event => {
  const note = event.notification, data = note.data || {};
  // Pause or Resume on the live one: the queue is told, and the live one's next update says so.
  if (event.action === 'hold' || event.action === 'resume') {
    event.waitUntil(fetch(`/queue/run/${event.action}`, { method: 'POST', credentials: 'same-origin' }).catch(() => {}));
    return;
  }
  if (note.tag !== 'live') note.close();
  event.waitUntil(openPanel(data.url || '/'));
});

// The browser renewed this device's push address: the panel keeps its choices under the new one.
self.addEventListener('pushsubscriptionchange', event => {
  event.waitUntil((async () => {
    const old = event.oldSubscription;
    const fresh = event.newSubscription || (old && await self.registration.pushManager.subscribe(
      { userVisibleOnly: true, applicationServerKey: old.options.applicationServerKey }));
    if (!fresh) return;
    await fetch('/api/push/device', {
      method: 'POST', credentials: 'same-origin', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ subscription: fresh.toJSON(), replaces: old && old.endpoint }),
    }).catch(() => {});
  })());
});
