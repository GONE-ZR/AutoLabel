/* Service Worker：预缓存应用外壳；API 与图片请求 network-only；
   静态资源 network-first（更新即时生效），离线时回退缓存 */
const CACHE = "autolabel-shell-v36";
const SHELL = [
  "/",
  "/offline.html",
  "/static/css/app.css",
  "/static/css/theme-dual.css",
  "/static/js/theme-boot.js",
  "/static/js/api.js",
  "/static/js/ui.js",
  "/static/js/snap.js",
  "/static/js/editor.js",
  "/static/js/app.js",
  "/static/manifest.webmanifest",
  "/static/icons/icon192.png",
  "/static/icons/icon512.png",
];

self.addEventListener("install", (e) => {
  // P2-10：addAll 一个 404 整个 SW 装不上（以后改文件名忘同步 SHELL 就会全站离线失效）。
  // 逐项缓存，失败的项记日志跳过，不阻塞安装。
  e.waitUntil(
    caches.open(CACHE).then((c) => Promise.allSettled(
      SHELL.map((u) => c.add(u).catch((err) => {
        try { console.warn("SW 预缓存失败（跳过）:", u, err); } catch (_e) { /* ignore */ }
      })))
    ).then(() => self.skipWaiting())
  );
});

self.addEventListener("activate", (e) => {
  e.waitUntil(
    caches.keys().then((keys) =>
      Promise.all(keys.filter((k) => k !== CACHE).map((k) => caches.delete(k)))
    ).then(() => self.clients.claim())
  );
});

self.addEventListener("fetch", (e) => {
  const url = new URL(e.request.url);
  // API 与图片请求：network-only，绝不缓存
  if (url.pathname.startsWith("/api/")) return;
  if (e.request.method !== "GET") return;
  // 页面导航：网络优先，离线回退（审计 🔵17：先试缓存的应用外壳 "/"，
  // 至少能进已缓存的登录壳；都没有再落到 offline.html）
  if (e.request.mode === "navigate") {
    e.respondWith(fetch(e.request).catch(() =>
      caches.match("/").then((hit) => hit || caches.match("/offline.html"))));
    return;
  }
  // 静态资源：network-first——有网时总是取最新（改版即时生效），离线回退缓存。
  // P2-10 两处修正：
  // 1) 缓存写入必须放进 e.waitUntil：裸 then 里的 promise 不被 SW 追踪，
  //    响应一旦返回 SW 就可能被浏览器终止，偶发丢缓存；
  // 2) 只有页面导航（navigate）才回退 offline.html（上面已处理）——给 .js/.css
  //    回 HTML 会以 MIME 不符被拒，看起来像「坏得更随机」；静态资源离线就直接失败。
  e.respondWith(
    fetch(e.request).then((resp) => {
      if (resp.ok && url.origin === location.origin) {
        const cl = resp.clone();
        e.waitUntil(caches.open(CACHE).then((c) => c.put(e.request, cl)));
      }
      return resp;
    }).catch(() => caches.match(e.request).then((hit) => hit || Response.error()))
  );
});
