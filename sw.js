// Plany lekcji – praca offline (wspólne dla wszystkich szkół).
// Strony planów: z internetu, gdy jest (od razu najnowsze dane); bez internetu – ostatnia wersja zapisana na telefonie.
const CACHE = "plany-v1";
const CORE = ["./", "./index.html", "./info.html", "./manifest.webmanifest", "./icon-192.png", "./icon-512.png", "./apple-touch-icon.png"];

self.addEventListener("install", e => {
  e.waitUntil(caches.open(CACHE).then(c => c.addAll(CORE)).then(() => self.skipWaiting()));
});

self.addEventListener("activate", e => {
  e.waitUntil(
    caches.keys()
      .then(keys => Promise.all(keys.filter(k => k !== CACHE).map(k => caches.delete(k))))
      .then(() => self.clients.claim())
  );
});

self.addEventListener("fetch", e => {
  const req = e.request;
  if (req.method !== "GET") return;
  const url = new URL(req.url);
  const font = url.hostname === "fonts.googleapis.com" || url.hostname === "fonts.gstatic.com";
  if (url.origin !== self.location.origin && !font) return;
  if (url.pathname.includes("/data/")) return;   // listy dla panelu – zawsze z internetu
  const own = url.origin === self.location.origin;
  const page = req.mode === "navigate" || (own && (url.pathname.endsWith("/") || url.pathname.endsWith(".html")));

  e.respondWith(caches.open(CACHE).then(async cache => {
    const key = page ? url.origin + (url.pathname.endsWith("/") ? url.pathname + "index.html" : url.pathname) : req;
    if (page) {
      const net = fetch(new Request(url.origin + url.pathname, { cache: "no-store" })).then(res => {
        if (res && res.ok) cache.put(key, res.clone());
        return res;
      });
      const timeout = new Promise(r => setTimeout(() => r(null), 4000));
      const res = await Promise.race([net.catch(() => null), timeout]);
      if (res && res.ok) return res;
      const cached = await cache.match(key);
      if (cached) return cached;
      return (await net.catch(() => null)) || new Response("Brak internetu, a strona nie była jeszcze zapisana na tym urządzeniu.", { status: 503, headers: { "Content-Type": "text/plain; charset=utf-8" } });
    }
    const cached = await cache.match(key);
    const network = fetch(req).then(res => {
      if (res && (res.ok || res.type === "opaque")) cache.put(key, res.clone());
      return res;
    }).catch(() => null);
    if (cached) { e.waitUntil(network); return cached; }
    return (await network) || new Response("", { status: 504 });
  }));
});
