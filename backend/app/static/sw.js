const CACHE_NAME = 'edumark-pwa-v1.4.0';
const LEGACY_CACHES = ['edumark-pwa-v0.7.0', 'edumark-pwa-v0.9.0', 'edumark-pwa-v1.2.0', 'edumark-pwa-v1.3.0', 'edumark-pwa-v1.3.1', 'edumark-pwa-v1.3.2'];
const APP_SHELL = [
  '/app',
  '/install',
  '/static/manifest.json',
  '/static/theme.css',
  '/static/theme.js',
  '/static/device-client.js',
  '/static/local-store.js',
  '/static/geometry-renderer.js',
  '/static/icons/icon-180.png',
  '/static/icons/icon-192.png',
  '/static/icons/icon-512.png',
];

self.addEventListener('install', (event) => {
  event.waitUntil(
    caches.open(CACHE_NAME)
      .then((cache) =>
        Promise.allSettled(
          APP_SHELL.map((url) =>
            fetch(new Request(url, { cache: 'reload' }))
              .then((res) => (res && res.ok ? cache.put(url, res) : null))
              .catch(() => null)
          )
        )
      )
      .catch(() => {})
  );
  self.skipWaiting();
});

self.addEventListener('activate', (event) => {
  event.waitUntil(
    caches.keys().then((keys) =>
      Promise.all(
        keys
          .filter((k) => k !== CACHE_NAME || LEGACY_CACHES.includes(k))
          .map((k) => caches.delete(k))
      )
    )
  );
  self.clients.claim();
});

self.addEventListener('fetch', (event) => {
  if (event.request.method !== 'GET' || event.request.url.includes('/api/')) {
    return;
  }
  event.respondWith(
    fetch(event.request).catch(() => caches.match(event.request))
  );
});
