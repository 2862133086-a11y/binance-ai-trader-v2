const BASE_PATH = new URL(self.registration.scope).pathname;
const CACHE_NAME = "binance-console-shell-v1";
const SHELL_URLS = [
  BASE_PATH,
  `${BASE_PATH}manifest.webmanifest`,
  `${BASE_PATH}icon.svg`,
];
const API_PATH = `${BASE_PATH}api`;
const HEALTH_PATH = `${BASE_PATH}healthz`;
const ASSETS_PATH = `${BASE_PATH}assets/`;

self.addEventListener("install", (event) => {
  event.waitUntil(
    caches.open(CACHE_NAME).then((cache) => cache.addAll(SHELL_URLS))
  );
  self.skipWaiting();
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches.keys().then((keys) => Promise.all(
      keys.filter((key) => key.startsWith("binance-console-shell-") && key !== CACHE_NAME)
        .map((key) => caches.delete(key))
    ))
  );
  self.clients.claim();
});

function isSensitiveRequest(request, url) {
  return request.method !== "GET"
    || url.origin !== self.location.origin
    || url.pathname === HEALTH_PATH
    || url.pathname === API_PATH
    || url.pathname.startsWith(`${API_PATH}/`)
    || request.headers.has("authorization")
    || request.headers.has("cookie");
}

async function cacheStaticResponse(request) {
  const cache = await caches.open(CACHE_NAME);
  const cached = await cache.match(request);
  if (cached) return cached;

  const response = await fetch(request);
  const cacheControl = response.headers.get("Cache-Control") || "";
  if (
    response.ok
    && response.type === "basic"
    && /(?:^|,)\\s*public\\b/i.test(cacheControl)
    && /\\bimmutable\\b/i.test(cacheControl)
    && !/no-store|no-cache|private/i.test(cacheControl)
  ) {
    await cache.put(request, response.clone());
  }
  return response;
}

self.addEventListener("fetch", (event) => {
  const request = event.request;
  const url = new URL(request.url);
  if (isSensitiveRequest(request, url)) return;

  if (request.mode === "navigate" && url.pathname.startsWith(BASE_PATH)) {
    event.respondWith(
      fetch(request).catch(async () => {
        const cache = await caches.open(CACHE_NAME);
        return (await cache.match(BASE_PATH)) || Response.error();
      })
    );
    return;
  }

  if (
    url.pathname.startsWith(ASSETS_PATH)
    && ["script", "style", "image", "font"].includes(request.destination)
  ) {
    event.respondWith(cacheStaticResponse(request));
  }
});
