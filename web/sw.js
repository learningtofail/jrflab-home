// Offline shell for the family page.
// Live status and feed files (status/...) and the alerts API (push/...) are never cached: a stale "Up" would be worse than "Can't check".
// The build replaces the two placeholders below. BUILD changes whenever any shipped file changes,
// so each release gets its own cache and the old one is deleted on activation.
const BUILD = "__BUILD__";
const SHELL = ["__SHELL__"];
const CACHE = `home-${BUILD}`;
const WAIT_MS = 4000;

// A response is worth keeping only when it came straight from this site. If the family sign-in is on and the person
// is signed out, the server redirects to the sign-in page; that must never be stored as if it were the real page.
const keepable = (response) => response.ok && response.type === "basic" && !response.redirected;

self.addEventListener("install", (event) => {
  event.waitUntil(
    caches.open(CACHE)
      .then(async (cache) => {
        await Promise.all(SHELL.map(async (url) => {
          const response = await fetch(new Request(url, { cache: "reload" }));
          if (!keepable(response)) throw new Error(`not cacheable: ${url}`);
          await cache.put(url, response);
        }));
      })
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
  for (const folder of ["status/", "push/"]) {
    if (url.pathname.startsWith(new URL(folder, self.registration.scope).pathname)) return; // live data and the alerts API: network only
  }
  event.respondWith(networkFirst(request));
});

async function networkFirst(request) {
  const cache = await caches.open(CACHE);
  try {
    const timeout = new Promise((_, reject) => setTimeout(() => reject(new Error("slow")), WAIT_MS));
    const response = await Promise.race([fetch(request), timeout]);
    if (keepable(response)) cache.put(request, response.clone());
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

// Alerts. A notification must be shown for every push (the browser requires it), so a bad payload still shows something.
self.addEventListener("push", (event) => {
  let data = {};
  try { data = event.data ? event.data.json() : {}; } catch { /* plain text or empty */ }
  event.waitUntil(self.registration.showNotification(data.title || "jrflab home", {
    body: data.body || "",
    tag: data.tag || undefined,
    icon: "pwa/icon-192.png",
    data: { url: typeof data.url === "string" ? data.url : "./" },
  }));
});

self.addEventListener("notificationclick", (event) => {
  event.notification.close();
  const target = new URL((event.notification.data && event.notification.data.url) || "./", self.registration.scope).href;
  event.waitUntil(self.clients.matchAll({ type: "window", includeUncontrolled: true }).then((open) => {
    const here = open.find((client) => client.url === target);
    return here ? here.focus() : self.clients.openWindow(target);
  }));
});
