// Offline support. vite.config.js fills in the version and the file list.
const APP_CACHE = "g1resq-app-__VERSION__";
const TILE_CACHE = "g1resq-tiles-v2";
const DATA_CACHE = "g1resq-data-v2";
const PRECACHE = "__PRECACHE__";
const MAX_TILES = 1500;
// The server sends "Vary: Origin", which would otherwise hide saved files from us
const ANY_ORIGIN = { ignoreVary: true };

// Only data without personal details may be stored here.
const PUBLIC_API = ["/api/map/roads", "/api/resources/hospitals", "/api/resources/ambulances"];

self.addEventListener("install", (event) => {
  event.waitUntil(
    (async () => {
      await (await caches.open(APP_CACHE)).addAll(PRECACHE);
      const data = await caches.open(DATA_CACHE);
      await Promise.allSettled(PUBLIC_API.map((url) => data.add(url)));
      await self.skipWaiting();
    })()
  );
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    (async () => {
      const keep = [APP_CACHE, TILE_CACHE, DATA_CACHE];
      const old = (await caches.keys()).filter((k) => k.startsWith("g1resq-") && !keep.includes(k));
      await Promise.all(old.map((k) => caches.delete(k)));
      await self.clients.claim();
    })()
  );
});

async function tile(request) {
  const cache = await caches.open(TILE_CACHE);
  const hit = await cache.match(request);
  if (hit) return hit;
  const resp = await fetch(request);
  if (resp.ok) {
    await cache.put(request, resp.clone());
    const keys = await cache.keys();
    if (keys.length > MAX_TILES) await Promise.all(keys.slice(0, 100).map((k) => cache.delete(k)));
  }
  return resp;
}

async function networkFirst(request, cacheName, key) {
  try {
    const resp = await fetch(request);
    if (resp.ok) {
      await (await caches.open(cacheName)).put(key, resp.clone());
      return resp;
    }
    if (resp.status < 500) return resp;
    return (await caches.match(key, ANY_ORIGIN)) || resp;
  } catch (err) {
    const hit = await caches.match(key, ANY_ORIGIN);
    if (hit) return hit;
    throw err;
  }
}

self.addEventListener("fetch", (event) => {
  const { request } = event;
  if (request.method !== "GET") return;
  const url = new URL(request.url);

  if (url.hostname.endsWith("tile.openstreetmap.org")) {
    event.respondWith(tile(request));
  } else if (url.origin !== self.location.origin) {
    return;
  } else if (url.pathname.startsWith("/api/")) {
    if (PUBLIC_API.includes(url.pathname)) event.respondWith(networkFirst(request, DATA_CACHE, url.pathname));
    // Reports and logins always go straight to the server
  } else if (request.mode === "navigate") {
    event.respondWith(networkFirst(request, APP_CACHE, "/"));   // newest version first
  } else {
    event.respondWith(caches.match(request, ANY_ORIGIN).then((hit) => hit || fetch(request)));
  }
});
