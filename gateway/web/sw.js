"use strict";
// Shows notifications sent by the gateway, also when the page is closed. It keeps no copy of the page or of any data:
// without a connection the page must not open with old numbers.
// the small mark in the status line of Android: it takes only the shape, white on nothing. Kept here, because a file of its own would need the login
const BADGE = "data:image/png;base64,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";
self.addEventListener("install", () => self.skipWaiting());
self.addEventListener("activate", (e) => e.waitUntil(self.clients.claim()));
self.addEventListener("push", (e) => {
  let m = {};
  try { m = e.data.json(); } catch {}
  const late = m.t && Date.now() / 1000 - m.t > 180;   // delivered late (no internet during the outage): say when it happened
  const at = m.t ? new Date(m.t * 1000).toLocaleTimeString(m.lang === "en" ? "en-GB" : m.lang || "uk", { hour: "2-digit", minute: "2-digit" }) : "";
  // the name of the dashboard is kept in manifest.json only
  const name = async () => { try { return (await (await fetch("/static/manifest.json")).json()).name; } catch { return "lux-local"; } };
  e.waitUntil((async () => self.registration.showNotification(m.title || await name(), {
    body: (late ? (m.at || "О {0}.").replace("{0}", at) + " " : "") + (m.body || ""), tag: m.tag || "lux", renotify: true, timestamp: m.t ? m.t * 1000 : Date.now(),
    icon: "/static/icon-180.png", badge: BADGE, lang: m.lang || "uk", requireInteraction: Boolean(m.urgent), data: { url: /^(grid|phase_|current_|switching)/.test(m.tag || "") ? "/#grid" : "/#now" } }))());
});
self.addEventListener("notificationclick", (e) => {
  e.notification.close();
  e.waitUntil((async () => {
    const open = await self.clients.matchAll({ type: "window", includeUncontrolled: true });
    if (open.length) { if (e.notification.data?.url === "/#grid") open[0].postMessage({ go: "grid" }); return open[0].focus(); }
    return self.clients.openWindow(e.notification.data?.url || "/");
  })());
});
