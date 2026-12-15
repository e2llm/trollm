// Build-time lists of static files. Never cache arbitrary requests, imported
// documents, downloads, user traces or the mounted-package API.
/* global EDITOR_BUILD, EDITOR_FILES, VIEWER_FILES */
const scope = self.registration.scope;
const prefix = "trollm-static:" + scope + ":";
const version = prefix + EDITOR_BUILD;
const address = (path) => new URL(path, scope).href;
const editor = new Set(EDITOR_FILES.map(address));
const viewer = new Set(VIEWER_FILES.map(address));

self.addEventListener("install", (event) => {
  event.waitUntil(
    caches.open(version).then((cache) => cache.addAll([...editor])),
  );
});
self.addEventListener("activate", (event) => {
  event.waitUntil(
    (async () => {
      for (const key of await caches.keys())
        if (key.startsWith(prefix) && key !== version) await caches.delete(key);
      await self.clients.claim();
    })(),
  );
});
self.addEventListener("fetch", (event) => {
  const req = event.request;
  if (
    req.method !== "GET" ||
    req.headers.has("authorization") ||
    req.headers.has("range")
  )
    return;
  const url = new URL(req.url);
  url.hash = "";
  // Both the editor and its Perfetto iframe navigate to directory URLs.
  // Store those responses under the corresponding inventory entries.
  const key =
    url.href === scope || url.href === address("perfetto/")
      ? new URL("index.html", url).href
      : url.href;
  if (!editor.has(key) && !viewer.has(key)) return;
  event.respondWith(
    (async () => {
      const cache = await caches.open(version);
      const cached = await cache.match(key);
      if (cached) return cached;
      const response = await fetch(req);
      if (response.ok && !response.redirected && response.type === "basic") {
        try {
          await cache.put(key, response.clone());
        } catch {
          /* cache may be full */
        }
      }
      return response;
    })(),
  );
});
