// Service worker de RentHome. La versión la pone el servidor al servir /sw.js.
// - Estáticos (CSS, JS, fuentes, iconos): se sirven de la caché y se renuevan por detrás.
// - Páginas: siempre de la red (llevan datos personales y no se guardan); sin conexión, aviso.
// - Todo lo demás (API, formularios, otras webs): no se toca.
const VERSION = "__VERSION__";
const CACHE = `renthome-${VERSION}`;
const OFFLINE = "/static/offline.html";
const PRECACHE = [
  OFFLINE,
  "/static/offline.css",
  `/static/css/app.css?v=${VERSION}`,
  `/static/js/app.js?v=${VERSION}`,
  `/static/js/passkeys.js?v=${VERSION}`,
  "/static/fonts/bricolage.woff2",
  "/static/fonts/instrument.woff2",
  "/static/icons/icon-192.png",
  "/static/icons/icon.svg",
];

self.addEventListener("install", (event) => {
  event.waitUntil(caches.open(CACHE).then((cache) => cache.addAll(PRECACHE)).then(() => self.skipWaiting()));
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches.keys()
      .then((keys) => Promise.all(keys.filter((key) => key.startsWith("renthome-") && key !== CACHE).map((key) => caches.delete(key))))
      .then(() => self.clients.claim()),
  );
});

const fromCacheThenRefresh = async (request) => {
  const cache = await caches.open(CACHE);
  const cached = await cache.match(request);
  const network = fetch(request).then((response) => {
    if (response.ok) cache.put(request, response.clone());
    return response;
  });
  if (cached) {
    network.catch(() => {}); // sin conexión: basta con lo guardado
    return cached;
  }
  return network;
};

const pageOrOffline = async (request) => {
  try {
    return await fetch(request);
  } catch (error) {
    const cache = await caches.open(CACHE);
    return (await cache.match(OFFLINE)) || Response.error();
  }
};

self.addEventListener("fetch", (event) => {
  const { request } = event;
  if (request.method !== "GET") return;
  const url = new URL(request.url);
  if (url.origin !== self.location.origin) return;
  if (request.mode === "navigate") {
    event.respondWith(pageOrOffline(request));
  } else if (url.pathname.startsWith("/static/")) {
    event.respondWith(fromCacheThenRefresh(request));
  }
});
