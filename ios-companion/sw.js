/* Parallax: only verified same-version app shell assets are stored offline.
 * Private API responses are always passed through and never cached. */
const VERSION = '0.7.3';
const CACHE = 'parallax-shell-v0.7.3';
const ASSETS = ['/', '/index.html', '/style.css', '/app.js', '/manifest.webmanifest', '/icon-192.png', '/icon-512.png', '/icon.svg'];

async function verifiedShell(cache) {
  // A manifest and all assets are fetched before any cache entry is updated.
  // This rejects a mixed release if Naroth switches versions mid-install.
  const manifestRes = await fetch('/update-manifest.json', {cache:'no-store'});
  if (!manifestRes.ok) throw new Error('Missing Parallax release manifest');
  const manifest = await manifestRes.json();
  if (manifest.format !== 'seth-ios-release-v1' || manifest.version !== VERSION ||
      !manifest.files || typeof manifest.files !== 'object') {
    throw new Error('Incorrect Parallax release identity');
  }
  const responses = await Promise.all(ASSETS.map(path => fetch(path, {cache:'no-store'})));
  if (responses.some(r => !r.ok)) throw new Error('Incomplete Parallax app shell');
  if (!crypto.subtle) throw new Error('Secure asset verification is unavailable');
  const checks = await Promise.all(responses.map(async (response, i) => {
    const file = ASSETS[i] === '/' ? 'index.html' : ASSETS[i].slice(1);
    const digest = await crypto.subtle.digest('SHA-256', await response.clone().arrayBuffer());
    const hex = Array.from(new Uint8Array(digest), b => b.toString(16).padStart(2,'0')).join('');
    return manifest.files[file] === hex;
  }));
  if (checks.some(ok => !ok)) throw new Error('Inconsistent Parallax release assets');
  // Only now store the fully checked shell. A failed install never activates.
  await Promise.all(responses.map((response, i) => cache.put(ASSETS[i], response)));
}

self.addEventListener('install', event => {
  event.waitUntil(caches.open(CACHE).then(verifiedShell).then(() => self.skipWaiting()));
});
self.addEventListener('activate', event => {
  event.waitUntil(Promise.all([
    caches.keys().then(keys => Promise.all(keys.filter(key => key !== CACHE && (key.startsWith('seth-ios-shell-') || key.startsWith('parallax-shell-'))).map(key => caches.delete(key)))),
    self.clients.claim()
  ]));
});
// A browser may evict individual cached files. Recover only by verifying the
// *entire* release again. Never silently substitute an unchecked network asset.
let repairPromise = null;
async function readShell(path) {
  const cache = await caches.open(CACHE);
  const cached = await cache.match(path);
  if (cached) return cached;
  if (!repairPromise) {
    repairPromise = verifiedShell(cache).finally(() => { repairPromise = null; });
  }
  try {
    await repairPromise;
    const restored = await cache.match(path);
    if (restored) return restored;
  } catch { /* Offline or inconsistent release: refuse mixed shell. */ }
  return new Response('Parallax verified shell unavailable. Reconnect to repair.', {
    status:503, headers:{'Content-Type':'text/plain; charset=utf-8', 'Cache-Control':'no-store'}
  });
}
self.addEventListener('fetch', event => {
  const url = new URL(event.request.url);
  if (event.request.method !== 'GET' || url.origin !== self.location.origin || url.pathname.startsWith('/api/')) return;
  if (!ASSETS.includes(url.pathname)) return;
  // No private API caching and no release mixing on cache eviction.
  event.respondWith(readShell(url.pathname));
});
