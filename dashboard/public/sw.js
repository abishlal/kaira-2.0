// Kaira only works with a live connection to her program, so nothing is cached except the "can't reach" page.
const CACHE = "kaira-offline-v1";
const OFFLINE = "/offline.html";

self.addEventListener("install", (e) => {
  e.waitUntil(caches.open(CACHE).then((c) => c.add(OFFLINE)));
  self.skipWaiting();
});

self.addEventListener("activate", (e) => {
  e.waitUntil(
    caches.keys()
      .then((keys) => Promise.all(keys.filter((k) => k !== CACHE).map((k) => caches.delete(k))))
      .then(() => self.clients.claim()),
  );
});

self.addEventListener("fetch", (e) => {
  // Only for opening a page: a form that is sent would lose what's in it, and arrive as a page that is opened.
  if (e.request.mode !== "navigate" || e.request.method !== "GET") return;
  // no-cache: always check for a rebuilt dashboard.
  e.respondWith(fetch(e.request.url, { cache: "no-cache" }).catch(() => caches.match(OFFLINE)));
});
