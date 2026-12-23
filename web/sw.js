// Keeps only the app shell for offline opening. Anything private (/api, /f) goes straight to the network, uncached.
const SHELL = ["/", "/app.js", "/style.css", "/icon.svg", "/display.woff2", "/manifest.webmanifest"];
const CACHE = "shell-4";
self.addEventListener("install", (e) => e.waitUntil(caches.open(CACHE).then((c) => c.addAll(SHELL)).then(() => self.skipWaiting())));
self.addEventListener("activate", (e) => e.waitUntil(caches.keys().then((k) => Promise.all(k.filter((x) => x !== CACHE).map((x) => caches.delete(x)))).then(() => self.clients.claim())));
self.addEventListener("fetch", (e) => {
  const u = new URL(e.request.url);
  if (e.request.method !== "GET" || u.origin !== location.origin || !SHELL.includes(u.pathname)) return;
  e.respondWith(fetch(e.request).then((r) => {
    if (r.ok) { const copy = r.clone(); e.waitUntil(caches.open(CACHE).then((c) => c.put(u.pathname, copy))); }
    return r;
  }).catch(() => caches.match(u.pathname)));
});
