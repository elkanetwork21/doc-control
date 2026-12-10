// Naikkan versi ini setiap kali file shell/aset berubah, supaya browser
// membuang cache lama. Strategi aset sekarang network-first, jadi perubahan
// tetap terlihat walau lupa menaikkan versi.
const CACHE_NAME = 'editgw-v27';
const SHELL = [
  './',
  './login.html',
  './setup',
  './index.html',
  './user',
  './doc-control',
  './administrator',
  './assets/app.css?v=27',
  './assets/theme.js?v=27',
  './assets/app.js?v=27',
  './assets/pwa-install.js?v=27',
  './assets/setup.js?v=27',
  './assets/user.js?v=27',
  './assets/doc-control.js?v=27',
  './assets/administrator.js?v=27',
  './manifest.json',
  './icon-192.png',
  './icon-512.png'
];

// Halaman pengganti saat gateway tidak bisa dihubungi (bukan form login).
function offlinePage() {
  const html = '<!doctype html><meta charset="utf-8">' +
    '<meta name="viewport" content="width=device-width, initial-scale=1">' +
    '<title>Gateway tidak bisa dihubungi</title>' +
    '<body style="font-family:system-ui,-apple-system,sans-serif;background:#f8fafc;color:#0f172a;padding:32px">' +
    '<h1 style="font-size:18px;margin:0 0 8px">Gateway tidak bisa dihubungi</h1>' +
    '<p style="font-size:14px;color:#64748b;max-width:52ch">Pastikan proses <code>run.py</code> ' +
    'masih jalan dan jaringan ke server tersedia, lalu muat ulang halaman ini. ' +
    'Sesi login Anda tidak dihapus.</p></body>';
  return new Response(html, { status: 503, headers: { 'Content-Type': 'text/html; charset=utf-8' } });
}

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
  // navigations: network first, fallback cache, lalu halaman offline.
  // Jangan pernah mengganti halaman peran dengan form login: pengguna yang sudah
  // login akan mengira sesinya hilang.
  if (e.request.mode === 'navigate') {
    e.respondWith(fetch(e.request).then((r) => {
      const c = r.clone();
      caches.open(CACHE_NAME).then((cache) => cache.put(e.request, c)).catch(() => {});
      return r;
    }).catch(() => caches.match(e.request).then((r) => r || offlinePage())));
    return;
  }
  // Aset statis: network first, cache hanya cadangan saat offline. Cache-first
  // membuat UI lama terus tampil setelah deploy (tombol/fitur baru tidak ada).
  if (url.origin !== self.location.origin) return;
  e.respondWith(fetch(e.request).then((r) => {
    if (r && r.status === 200) {
      const c = r.clone();
      caches.open(CACHE_NAME).then((cache) => cache.put(e.request, c)).catch(() => {});
    }
    return r;
  }).catch(() => caches.match(e.request)));
});
