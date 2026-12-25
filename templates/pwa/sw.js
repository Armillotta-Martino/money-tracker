{% load static %}// Service worker: lets the quick-add page open without a connection.
// Data is never stored here; offline entries are queued by app.js.
const CACHE = "money-v15";
const SHELL = [
  "/add/",
  "{% static 'css/app.css' %}",
  "{% static 'js/app.js' %}",
  "{% static 'icons/icon-192.png' %}",
];

self.addEventListener("install", (event) => {
  event.waitUntil(caches.open(CACHE).then((c) => c.addAll(SHELL)).catch(() => {}));
  self.skipWaiting();
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches.keys().then((keys) =>
      Promise.all(keys.filter((k) => k !== CACHE).map((k) => caches.delete(k))))
  );
  self.clients.claim();
});

self.addEventListener("fetch", (event) => {
  const req = event.request;
  if (req.method !== "GET") return;
  const url = new URL(req.url);
  if (url.origin !== location.origin) return;

  if (req.mode === "navigate") {
    // Pages: always try the server first (fresh data), cache only /add/.
    event.respondWith(
      fetch(req)
        .then((resp) => {
          if (url.pathname === "/add/" && resp.ok) {
            const copy = resp.clone();
            caches.open(CACHE).then((c) => c.put("/add/", copy));
          }
          return resp;
        })
        .catch(() => caches.match("/add/"))
    );
    return;
  }

  if (url.pathname.startsWith("/static/")) {
    event.respondWith(caches.match(req).then((hit) => hit || fetch(req)));
  }
});
