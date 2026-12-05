// Offline support. Everything the app is made of is fetched when it is installed; the page itself
// is taken fresh from the network when there is one and from the cache when there is not.
const CACHE = "evcosim-60456ca963c8";
const FILES = ["./", "evcosim.zip", "icon-192.png", "icon-512.png", "index.html", "manifest.webmanifest", "sample.ucjp", "pyodide/pyodide.mjs", "pyodide/pyodide.asm.mjs", "pyodide/pyodide.asm.wasm", "pyodide/python_stdlib.zip", "pyodide/pyodide-lock.json"];
self.addEventListener("install", e => e.waitUntil(caches.open(CACHE).then(c => c.addAll(FILES)).then(() => self.skipWaiting())));
self.addEventListener("activate", e => e.waitUntil(caches.keys()
  .then(keys => Promise.all(keys.filter(k => k !== CACHE).map(k => caches.delete(k)))).then(() => self.clients.claim())));
self.addEventListener("fetch", e => {
  if (e.request.method !== "GET") return;
  const host = new URL(e.request.url).host;                 // the app's own files and its fonts; anything else (the GitHub API) goes straight out
  if (host !== location.host && !/^fonts[.](googleapis|gstatic)[.]com$/.test(host)) return;
  const page = e.request.mode === "navigate";
  e.respondWith((async () => {
    const cache = await caches.open(CACHE);
    if (!page) { const hit = await cache.match(e.request); if (hit) return hit; }
    try {
      const res = await fetch(e.request);
      if (res.ok || res.type === "opaque") cache.put(e.request, res.clone());   // fonts are kept for offline use too
      return res;
    } catch (err) {
      return (await cache.match(e.request)) || (page ? cache.match("index.html") : Response.error());
    }
  })());
});
