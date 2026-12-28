import { isLumioDesktop } from "./lib";

// Web Push (docs/NUDGES.md): notifications in this browser even with no Lumio tab open.
// "install": an iPhone or iPad only allows them once Lumio is on the Home Screen.
export type PushState = "unsupported" | "desktop" | "install" | "blocked" | "off" | "on";

const isPhone = () => /Android|iPhone|iPad|iPod|Mobile/i.test(navigator.userAgent) || isAppleTouch();
const isAppleTouch = () => /iPhone|iPad|iPod/.test(navigator.userAgent) || (/Macintosh/.test(navigator.userAgent) && navigator.maxTouchPoints > 1);

async function registration() {
  await navigator.serviceWorker.register("/sw.js");
  return navigator.serviceWorker.ready;
}

export async function pushState(): Promise<PushState> {
  if (typeof window === "undefined") return "unsupported";
  if (isLumioDesktop()) return "desktop";
  if (!("serviceWorker" in navigator) || !("PushManager" in window) || !("Notification" in window)) {
    const installed = window.matchMedia("(display-mode: standalone)").matches;
    return isAppleTouch() && !installed ? "install" : "unsupported";
  }
  if (Notification.permission === "denied") return "blocked";
  if (Notification.permission !== "granted") return "off";
  const reg = await navigator.serviceWorker.getRegistration("/");
  return (await reg?.pushManager.getSubscription()) ? "on" : "off";
}

async function post(path: string, body: object = {}) {
  const res = await fetch(`/api/nudges/push/${path}`, {
    method: "POST",
    credentials: "include",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(typeof data.detail === "string" ? data.detail : "Notifications couldn't be turned on. Try again.");
  return data;
}

function bytes(key: string) {
  const raw = atob(key.replace(/-/g, "+").replace(/_/g, "/").padEnd(Math.ceil(key.length / 4) * 4, "="));
  return Uint8Array.from(raw, (c) => c.charCodeAt(0));
}

const encoded = (buffer: ArrayBuffer | null) =>
  btoa(String.fromCharCode(...new Uint8Array(buffer || new ArrayBuffer(0)))).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");

async function save(sub: PushSubscription) {
  await post("subscribe", { endpoint: sub.endpoint, p256dh: encoded(sub.getKey("p256dh")), auth: encoded(sub.getKey("auth")), mobile: isPhone() });
}

/** Ask for permission (call it from a click) and register this browser. */
export async function enablePush(): Promise<PushState> {
  if ((await Notification.requestPermission()) !== "granted") return pushState();
  const [reg, res] = await Promise.all([registration(), fetch("/api/nudges/push/key", { credentials: "include" })]);
  if (!res.ok) throw new Error("Notifications couldn't be turned on. Try again.");
  const key = bytes((await res.json()).key);
  let sub = await reg.pushManager.getSubscription();
  if (sub && encoded(sub.options.applicationServerKey) !== encoded(key.buffer)) {
    await sub.unsubscribe(); // made for another installation's key
    sub = null;
  }
  sub = sub || (await reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: key }));
  await save(sub);
  window.dispatchEvent(new Event("push-changed"));
  return "on";
}

export async function disablePush(): Promise<PushState> {
  const reg = await navigator.serviceWorker.getRegistration("/");
  const sub = await reg?.pushManager.getSubscription();
  if (sub) {
    await post("unsubscribe", { endpoint: sub.endpoint });
    await sub.unsubscribe();
  }
  window.dispatchEvent(new Event("push-changed"));
  return "off";
}

export const testPush = () => post("test");

/** Tell the server again who uses this browser, once per tab: sign-ins change, and browsers renew their push address. */
export async function syncPush(userId: string) {
  try {
    const mark = `lumio.push.synced.${userId}`;
    if (sessionStorage.getItem(mark) || (await pushState()) !== "on") return;
    const sub = await (await navigator.serviceWorker.getRegistration("/"))?.pushManager.getSubscription();
    if (!sub) return;
    await save(sub);
    sessionStorage.setItem(mark, "1");
  } catch {
    /* tried again on the next page */
  }
}
