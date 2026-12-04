/*
 * The Service Worker.
 *
 * Why it exists: Android will not offer "Add to Home screen" until a site has a worker
 * with a fetch handler, and a cached copy of the CSS/JS means the second launch draws
 * the table immediately instead of flashing unstyled HTML first.
 *
 * What it deliberately does NOT cache: pages and API endpoints. Everything here is about
 * "what happened a second ago" -- whose turn it is, what the auction shows, whether the
 * director paused play. Serving that from a cache would show a stale table with nothing
 * on screen to tell the player it is stale. So only /static/ goes through the cache.
 */
const CACHE_PREFIX = "bridge-static-";

// Bump this when the caching rules change; the activate handler deletes every other
// bridge-static-* cache, so old entries never pile up.
const CACHE_NAME = `${CACHE_PREFIX}v1`;

self.addEventListener("install", () => {
  // Don't sit in "waiting" while the player stares at a page served by the old worker.
  self.skipWaiting();
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    (async () => {
      const names = await caches.keys();
      await Promise.all(
        names
          .filter((name) => name.startsWith(CACHE_PREFIX) && name !== CACHE_NAME)
          .map((name) => caches.delete(name)),
      );
      await self.clients.claim();
    })(),
  );
});

self.addEventListener("fetch", (event) => {
  const request = event.request;

  // POSTs (playing a card, submitting an auction) must never be replayed from a cache.
  if (request.method !== "GET") {
    return;
  }

  const url = new URL(request.url);
  if (url.origin !== self.location.origin) {
    return;
  }
  if (!url.pathname.startsWith("/static/")) {
    // Pages, the event stream, the JSON state endpoints: straight to the network.
    return;
  }

  event.respondWith(staleWhileRevalidate(request));
});

async function staleWhileRevalidate(request) {
  const cache = await caches.open(CACHE_NAME);
  const cached = await cache.match(request);

  const fromNetwork = fetch(request)
    .then((response) => {
      // Opaque and error responses would poison the cache with something unusable.
      if (response.ok && response.type === "basic") {
        cache.put(request, response.clone());
      }
      return response;
    })
    .catch(() => cached);

  // Answer from the cache when we can, and let the refresh land in the background; the
  // first visit still works because `cached` is undefined and we await the network.
  return cached || fromNetwork;
}