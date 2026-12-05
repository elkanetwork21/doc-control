const CACHE_NAME = 'editgw-v5';
const SHELL = [
  './',
  './login.html',
  './index.html',
  './user',
  './doc-control',
  './administrator',
  './assets/app.css',
  './assets/app.js',
  './assets/user.js',
  './assets/doc-control.js',
  './assets/administrator.js',
  './manifest.json',
  './icon-192.png',
  './icon-512.png'
];

self.addEventListener('install', (e) => {
  e.waitUntil(caches.open(CACHE_NAME).then((c) => c.addAll(SHELL)).catch(() => {}));
  self.skipWaiting();
});

self.addEventListener('activate', (e) => {
  e.waitUntil(caches.keys().then((keys) =>
    Promise.all(keys.filter((k) => k !== CACHE_NAME).map((k) => caches.delete(k)))));
  self.clients.claim();
});

self.addEventListener('fetch', (e) => {
  const url = new URL(e.request.url);
  // API: network only, fallback JSON offline
  if (url.pathname.startsWith('/api/')) {
    e.respondWith(fetch(e.request).catch(() =>
      new Response(JSON.stringify({ ok: false, error: 'offline' }), {
        status: 503, headers: { 'Content-Type': 'application/json; charset=utf-8' }
      })));
    return;
  }
  if (e.request.method !== 'GET') return;
  // navigations: network first, fallback cache, then index
  if (e.request.mode === 'navigate') {
    e.respondWith(fetch(e.request).then((r) => {
      const c = r.clone();
      caches.open(CACHE_NAME).then((cache) => cache.put(e.request, c)).catch(() => {});
      return r;
    }).catch(() => caches.match(e.request).then((r) => r || caches.match('./login.html')));
    return;
  }
  // static: cache first
  e.respondWith(caches.match(e.request).then((cached) => {
    if (cached) return cached;
    return fetch(e.request).then((r) => {
      if (r && r.status === 200) {
        const c = r.clone();
        caches.open(CACHE_NAME).then((cache) => cache.put(e.request, c)).catch(() => {});
      }
      return r;
    }).catch(() => cached);
  }));
});
