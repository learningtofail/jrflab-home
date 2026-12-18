// Offline shell for the family page.
// Live status and feed files (status/...) are never cached: a stale "Up" would be worse than "Can't check".
// The build replaces the two placeholders below. BUILD changes whenever any shipped file changes,
// so each release gets its own cache and the old one is deleted on activation.
const BUILD = "__BUILD__";
const SHELL = ["__SHELL__"];
const CACHE = `home-${BUILD}`;
const WAIT_MS = 4000;

self.addEventListener("install", (event) => {
  event.waitUntil(
    caches.open(CACHE)
      .then((cache) => cache.addAll(SHELL.map((url) => new Request(url, { cache: "reload" }))))
      .then(() => self.skipWaiting()),
  );
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches.keys()
      .then((keys) => Promise.all(keys.filter((k) => k.startsWith("home-") && k !== CACHE).map((k) => caches.delete(k))))
      .then(() => self.clients.claim()),
  );
});

self.addEventListener("fetch", (event) => {
  const request = event.request;
  if (request.method !== "GET") return;
  const url = new URL(request.url);
  if (url.origin !== self.location.origin) return;
  const live = new URL("status/", self.registration.scope).pathname;
  if (url.pathname.startsWith(live)) return; // straight to the network, never stored
  event.respondWith(networkFirst(request));
});

async function networkFirst(request) {
  const cache = await caches.open(CACHE);
  try {
    const timeout = new Promise((_, reject) => setTimeout(() => reject(new Error("slow")), WAIT_MS));
    const response = await Promise.race([fetch(request), timeout]);
    if (response.ok) cache.put(request, response.clone());
    return response;
  } catch (error) {
    const kept = await cache.match(request, { ignoreSearch: true });
    if (kept) return kept;
    if (request.mode === "navigate") {
      const home = await cache.match(new URL("./", self.registration.scope).href);
      if (home) return home;
    }
    throw error;
  }
}
