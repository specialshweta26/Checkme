// Lumio's service worker: only notifications (docs/NUDGES.md "Web Push"). It caches nothing, so pages are always fresh.
self.addEventListener("install", () => self.skipWaiting());
self.addEventListener("activate", (event) => event.waitUntil(self.clients.claim()));

self.addEventListener("push", (event) => {
  let data = {};
  try {
    data = event.data ? event.data.json() : {};
  } catch {
    /* shown as a plain notification below */
  }
  event.waitUntil(
    self.registration.showNotification(data.title || "Lumio", {
      body: data.body || "",
      tag: data.tag || undefined,
      icon: "/icons/icon-192.png",
      badge: "/icons/icon-192.png",
      data: { url: data.url || "/" },
    }),
  );
});

self.addEventListener("notificationclick", (event) => {
  event.notification.close();
  // Only Lumio's own pages open in Lumio's window; anything else opens as its own page.
  const url = new URL((event.notification.data && event.notification.data.url) || "/", self.location.origin);
  event.waitUntil(
    (async () => {
      if (url.origin === self.location.origin) {
        const open = await self.clients.matchAll({ type: "window", includeUncontrolled: true });
        for (const client of open) {
          try {
            await client.focus();
            await client.navigate(url.href);
            return;
          } catch {
            /* that window can't be used; try the next, else open a new one */
          }
        }
      }
      await self.clients.openWindow(url.href);
    })(),
  );
});
