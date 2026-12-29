"use client";

// Appearance (docs/APPEARANCE.md): text size, corners, borders, theme colours, fonts and background.
//
// Everything is applied as CSS custom properties, classes and one data attribute at the root, so every page restyles
// live. Settings are saved per user on the API (GET/PUT /api/me/appearance) and cached in localStorage together with
// the compiled variables; a tiny script at the top of <body> (BOOT_SCRIPT) paints that cache before the first frame.

import { useEffect, useState } from "react";

export type Mode = "light" | "dark" | "auto";
export type Radius = "none" | "subtle" | "default" | "round";
export type Contrast = "subtle" | "default" | "strong";
export type BgKind = "mesh" | "solid" | "image";
export type BorderKey = "cards" | "controls" | "dividers" | "frame";
export type FontSlot = "title" | "heading" | "body" | "mono" | "serif";
export type Palette = Record<string, string>;
export type CustomTheme = { id: string; name: string; base: string; light: Palette; dark: Palette };
export type Appearance = {
  size: number;
  radius: Radius;
  contrast: Contrast;
  borders: Record<BorderKey, boolean>;
  mode: Mode;
  theme: string;
  fonts: Partial<Record<FontSlot, string>>;
  custom_themes: CustomTheme[];
  background: { kind: BgKind; image?: string };
};

export const SIZE_MIN = 12;
export const SIZE_MAX = 28;
export const SIZE_DEFAULT = 16;
export const TEXT_SIZES: [string, number][] = [
  ["Small", 14],
  ["Medium", 16],
  ["Large", 18],
  ["Extra large", 20],
];
export const RADIUS_K: Record<Radius, number> = { none: 0, subtle: 0.5, default: 1, round: 1.5 };
const CONTRAST_K: Record<Contrast, number> = { subtle: 0.55, default: 1, strong: 1.8 };

export const DEFAULT_APPEARANCE: Appearance = {
  size: SIZE_DEFAULT,
  radius: "default",
  contrast: "default",
  borders: { cards: true, controls: true, dividers: true, frame: true },
  mode: "dark",
  theme: "lumio",
  fonts: {},
  custom_themes: [],
  background: { kind: "mesh" },
};

// --- colours ------------------------------------------------------------------------------------------------------

export const COLOUR_GROUPS: { title: string; rows: [string, string][] }[] = [
  {
    title: "Surfaces",
    rows: [
      ["--bg", "Page background"],
      ["--surface", "Surface"],
      ["--panel", "Panel"],
      ["--surface-sunken", "Surface sunken"],
      ["--lift", "Surface hover"],
      ["--sidebar", "Sidebar"],
      ["--field", "Field"],
    ],
  },
  {
    title: "Text",
    rows: [
      ["--text", "Content"],
      ["--muted", "Muted"],
      ["--faint", "Faint"],
      ["--accent", "Accent"],
      ["--on-accent", "On accent"],
    ],
  },
  {
    title: "Status",
    rows: [
      ["--ok", "Success"],
      ["--warn", "Warning"],
      ["--danger", "Danger"],
    ],
  },
];

type Preset = { id: string; name: string; light: Palette; dark: Palette };
const pal = (bg: string, surface: string, panel: string, sunken: string, lift: string, sidebar: string, field: string, text: string, muted: string, faint: string, accent: string, onAccent: string, ok: string, warn: string, danger: string): Palette => ({
  "--bg": bg,
  "--surface": surface,
  "--panel": panel,
  "--surface-sunken": sunken,
  "--lift": lift,
  "--sidebar": sidebar,
  "--field": field,
  "--text": text,
  "--muted": muted,
  "--faint": faint,
  "--accent": accent,
  "--on-accent": onAccent,
  "--ok": ok,
  "--warn": warn,
  "--danger": danger,
});

// Lumio's own look first (it is the default, and applying it changes nothing), then a few original alternatives.
export const PRESETS: Preset[] = [
  {
    id: "lumio",
    name: "Lumio",
    light: pal("#ffffff", "#ffffff", "#ffffff", "#fff8f2", "#fff3e8", "#ffeedf", "#ffffff", "#24152f", "#6b5566", "#7a6272", "#b83c06", "#ffffff", "#17976b", "#c98a00", "#d63a4e"),
    dark: pal("#17101f", "#271b33", "#21172c", "#1c1326", "#2b1f37", "#20152b", "#1c1326", "#fcf5f3", "#cdbccb", "#a793a8", "#ffa866", "#2b1208", "#34c77b", "#f5a524", "#f2707d"),
  },
  {
    id: "classic-blue",
    name: "Classic blue",
    light: pal("#f4f6fb", "#ffffff", "#ffffff", "#f6f8fc", "#f1f4fa", "#ffffff", "#ffffff", "#111827", "#64748b", "#94a3b8", "#2f6bff", "#ffffff", "#16a34a", "#d97706", "#dc4d5d"),
    dark: pal("#090b10", "#16181f", "#16181f", "#0f1116", "#1b1d24", "#101218", "#111318", "#f6f7fb", "#b7bcc8", "#8d93a1", "#4d84ff", "#ffffff", "#34c77b", "#f5a524", "#f2707d"),
  },
  {
    id: "ocean",
    name: "Ocean",
    light: pal("#eef5f9", "#ffffff", "#ffffff", "#f3f8fb", "#e6f0f6", "#f7fbfd", "#ffffff", "#0c2633", "#4d6b7a", "#86a1ae", "#0b7fa8", "#ffffff", "#118a5c", "#c27a0e", "#d1495b"),
    dark: pal("#06141c", "#0d212c", "#0f2632", "#081a23", "#123040", "#0a1b24", "#0a1d27", "#e4f3f9", "#a5c3d0", "#7896a3", "#2bb3d9", "#04141b", "#38c98a", "#f0b13c", "#f27a86"),
  },
  {
    id: "sepia",
    name: "Sepia",
    light: pal("#f6efe4", "#fdf9f2", "#fbf6ec", "#f3ebdd", "#eee3d2", "#f9f3e8", "#fffcf6", "#3a2f25", "#7a6956", "#a89580", "#b0642c", "#ffffff", "#4f8a3c", "#c0801a", "#c2453d"),
    dark: pal("#17120d", "#231c15", "#261e17", "#1c1611", "#30271e", "#1b1510", "#1f1913", "#f1e6d6", "#c4b29c", "#97866f", "#dd8c4f", "#1d130a", "#7cbf62", "#e3a640", "#ea7a6d"),
  },
  {
    id: "forest",
    name: "Forest",
    light: pal("#eef3ec", "#fbfdfa", "#ffffff", "#f2f6f0", "#e5ede2", "#f6f9f4", "#ffffff", "#15261a", "#56705c", "#8ea493", "#2d7a4b", "#ffffff", "#2f8f4e", "#b9781b", "#c0473f"),
    dark: pal("#0a120c", "#121e15", "#142218", "#0d1710", "#1a2b1e", "#0e1810", "#0f1a12", "#e2efe4", "#a9c2ae", "#7c9481", "#4fc27d", "#06140b", "#55cf86", "#e8b04a", "#ef7b72"),
  },
  {
    id: "midnight",
    name: "Midnight",
    light: pal("#f0f0f8", "#ffffff", "#ffffff", "#f5f5fb", "#e9e8f5", "#f8f8fd", "#ffffff", "#1b1a33", "#626080", "#9896b3", "#6a4de0", "#ffffff", "#2e9a62", "#c9840f", "#d4475f"),
    dark: pal("#0a0a17", "#14142a", "#16162e", "#0e0e1f", "#1e1d3a", "#0e0e20", "#101022", "#ecebff", "#b4b2d6", "#8583a8", "#8b78ff", "#ffffff", "#4ccf8c", "#f1b247", "#f47b92"),
  },
  {
    id: "blossom",
    name: "Blossom",
    light: pal("#fbf2f4", "#fffafb", "#ffffff", "#f8edf0", "#f3e2e7", "#fdf6f8", "#ffffff", "#33191f", "#7d5a63", "#ad8f97", "#c13f6c", "#ffffff", "#3f8f5b", "#c27c1a", "#cf3f45"),
    dark: pal("#160b0f", "#22131a", "#26151d", "#1b0e13", "#301b24", "#1a0d12", "#1d1015", "#f8e7ec", "#d0afb9", "#a2838c", "#f0679a", "#22060f", "#62c98a", "#eeb14c", "#f47a7a"),
  },
];

export function themeById(a: Appearance, id: string): { id: string; name: string; light: Palette; dark: Palette; custom: boolean } {
  const custom = a.custom_themes.find((t) => t.id === id);
  if (custom) {
    const base = PRESETS.find((p) => p.id === custom.base) || PRESETS[0];
    return { id: custom.id, name: custom.name, light: { ...base.light, ...custom.light }, dark: { ...base.dark, ...custom.dark }, custom: true };
  }
  const preset = PRESETS.find((p) => p.id === id) || PRESETS[0];
  return { ...preset, custom: false };
}

const clamp = (n: number, lo: number, hi: number) => Math.min(hi, Math.max(lo, n));
function rgb(hex: string): [number, number, number] {
  const h = /^#?([0-9a-f]{6})$/i.exec(hex.trim())?.[1] || "000000";
  return [parseInt(h.slice(0, 2), 16), parseInt(h.slice(2, 4), 16), parseInt(h.slice(4, 6), 16)];
}
function alpha(hex: string, a: number) {
  const [r, g, b] = rgb(hex);
  return `rgba(${r}, ${g}, ${b}, ${Math.round(clamp(a, 0, 1) * 1000) / 1000})`;
}
function mix(hex: string, other: string, t: number) {
  const a = rgb(hex);
  const b = rgb(other);
  return "#" + a.map((v, i) => Math.round(v + (b[i] - v) * t).toString(16).padStart(2, "0")).join("");
}

/** Lines and field borders: drawn in the text colour, more or less opaque with the border contrast. */
function lineVars(text: string, mode: "light" | "dark", contrast: Contrast): Palette {
  const k = CONTRAST_K[contrast];
  const dark = mode === "dark";
  return {
    "--line": alpha(text, (dark ? 0.1 : 0.09) * k),
    "--line-strong": alpha(text, 0.16 * k),
    "--field-border": alpha(text, (dark ? 0.16 : 0.18) * k),
    "--field-border-hover": alpha(text, (dark ? 0.28 : 0.3) * k),
  };
}

/** Every variable a palette drives, including those derived from it (hover, soft fills, rings, lines, mesh). */
function paletteVars(p: Palette, mode: "light" | "dark", contrast: Contrast): Palette {
  const dark = mode === "dark";
  const accent = p["--accent"];
  const out: Palette = { ...p };
  out["--panel"] = alpha(p["--panel"], dark ? 0.72 : 1);
  out["--sidebar"] = alpha(p["--sidebar"], dark ? 0.6 : 0.88);
  out["--accent-hover"] = mix(accent, dark ? "#ffffff" : "#000000", dark ? 0.15 : 0.08);
  out["--accent-edge"] = mix(accent, "#000000", 0.4);
  out["--accent-soft"] = alpha(accent, dark ? 0.14 : 0.1);
  out["--highlight"] = dark ? out["--accent-hover"] : accent;
  out["--highlight-soft"] = alpha(accent, 0.12);
  out["--user"] = accent;
  // The stylesheet's own look has a brighter fill, a sunrise and three card tints; a theme makes them from its accent.
  out["--on-user"] = p["--on-accent"];
  out["--fill"] = accent;
  out["--fill-hover"] = out["--accent-hover"];
  out["--on-fill"] = p["--on-accent"];
  out["--sun-a"] = mix(accent, dark ? "#ffffff" : "#000000", 0.08);
  out["--sun-b"] = accent;
  out["--sun-ink"] = p["--on-accent"];
  [accent, p["--ok"], p["--warn"]].forEach((c, i) => {
    out[`--tint-${"abc"[i]}`] = mix(c, p["--surface"], dark ? 0.72 : 0.8);
    out[`--tint-${"abc"[i]}-ink`] = p["--text"];
  });
  out["--focus-ring"] = `0 0 0 3px ${alpha(accent, dark ? 0.32 : 0.17)}`;
  out["--surface-glass"] = dark ? alpha(p["--text"], 0.06) : alpha(p["--surface"], 0.82);
  out["--edge"] = dark ? "rgba(0, 0, 0, 0.55)" : alpha(p["--text"], 0.16);
  for (const s of ["ok", "warn", "danger"]) {
    const c = p[`--${s}`];
    out[`--${s}-text`] = dark ? mix(c, "#ffffff", 0.3) : mix(c, "#000000", 0.22);
    out[`--${s}-soft`] = alpha(c, dark ? 0.14 : s === "warn" ? 0.12 : 0.1);
  }
  out["--mesh-a"] = alpha(accent, dark ? 0.22 : 0.08);
  out["--mesh-b"] = dark ? alpha(p["--warn"], 0.12) : alpha(p["--danger"], 0.04);
  out["--mesh-c"] = dark ? alpha(p["--ok"], 0.1) : alpha(p["--ok"], 0.04);
  out["--bg-veil"] = alpha(p["--bg"], dark ? 0.55 : 0.45);
  return { ...out, ...lineVars(p["--text"], mode, contrast) };
}

// --- fonts --------------------------------------------------------------------------------------------------------

export type FontOption = { id: string; label: string; kind: "sans" | "serif" | "mono"; stack: string; google?: string };
export const FONTS: FontOption[] = [
  { id: "figtree", label: "Figtree", kind: "sans", stack: 'Figtree, system-ui, sans-serif' },
  { id: "gabarito", label: "Gabarito", kind: "sans", stack: 'Gabarito, system-ui, sans-serif' },
  { id: "plex-sans", label: "IBM Plex Sans", kind: "sans", stack: '"IBM Plex Sans", "Segoe UI", sans-serif', google: "IBM+Plex+Sans:wght@400;500;600;700" },
  { id: "inter", label: "Inter", kind: "sans", stack: "Inter, system-ui, sans-serif", google: "Inter:wght@400;500;600;700" },
  { id: "dm-sans", label: "DM Sans", kind: "sans", stack: '"DM Sans", system-ui, sans-serif', google: "DM+Sans:wght@400;500;600;700" },
  { id: "space-grotesk", label: "Space Grotesk", kind: "sans", stack: '"Space Grotesk", system-ui, sans-serif', google: "Space+Grotesk:wght@400;500;600;700" },
  { id: "atkinson", label: "Atkinson Hyperlegible", kind: "sans", stack: '"Atkinson Hyperlegible", system-ui, sans-serif', google: "Atkinson+Hyperlegible:wght@400;700" },
  { id: "system-sans", label: "System", kind: "sans", stack: 'system-ui, -apple-system, "Segoe UI", Roboto, sans-serif' },
  { id: "newsreader", label: "Newsreader (serif)", kind: "serif", stack: 'Newsreader, "Times New Roman", serif', google: "Newsreader:opsz,wght@6..72,400;6..72,500;6..72,600" },
  { id: "source-serif", label: "Source Serif", kind: "serif", stack: '"Source Serif 4", Georgia, serif', google: "Source+Serif+4:opsz,wght@8..60,400;8..60,600" },
  { id: "lora", label: "Lora", kind: "serif", stack: "Lora, Georgia, serif", google: "Lora:wght@400;500;600" },
  { id: "merriweather", label: "Merriweather", kind: "serif", stack: "Merriweather, Georgia, serif", google: "Merriweather:wght@400;700" },
  { id: "georgia", label: "Georgia", kind: "serif", stack: 'Georgia, "Times New Roman", serif' },
  { id: "plex-mono", label: "IBM Plex Mono", kind: "mono", stack: '"IBM Plex Mono", ui-monospace, monospace', google: "IBM+Plex+Mono:wght@400;500" },
  { id: "jetbrains-mono", label: "JetBrains Mono", kind: "mono", stack: '"JetBrains Mono", ui-monospace, monospace', google: "JetBrains+Mono:wght@400;500" },
  { id: "fira-code", label: "Fira Code", kind: "mono", stack: '"Fira Code", ui-monospace, monospace', google: "Fira+Code:wght@400;500" },
  { id: "system-mono", label: "System mono", kind: "mono", stack: "ui-monospace, SFMono-Regular, Menlo, monospace" },
];
export const FONT_SLOTS: { slot: FontSlot; label: string; kinds: FontOption["kind"][]; cssVar: string }[] = [
  { slot: "title", label: "Title", kinds: ["serif", "sans"], cssVar: "--font-title" },
  { slot: "heading", label: "Heading", kinds: ["serif", "sans"], cssVar: "--font-heading" },
  { slot: "body", label: "Body", kinds: ["sans", "serif"], cssVar: "--font-ui" },
  { slot: "mono", label: "Monospace", kinds: ["mono"], cssVar: "--font-mono" },
  { slot: "serif", label: "Serif", kinds: ["serif"], cssVar: "--font-display" },
];

// --- compile and apply ----------------------------------------------------------------------------------------------

/** What the boot script and applyNow() paint: root (html) properties, body properties per mode, classes, bg. */
export type Compiled = { root: Palette; body: Palette; light: Palette; dark: Palette; cls: string[]; bg: BgKind; fonts: string[] };

export function compile(a: Appearance): Compiled {
  const root: Palette = {};
  const body: Palette = {};
  if (a.size !== SIZE_DEFAULT) root["font-size"] = `${clamp(Math.round(a.size), SIZE_MIN, SIZE_MAX)}px`;
  if (a.radius !== "default") root["--radius-k"] = String(RADIUS_K[a.radius]);
  const cls = (Object.keys(a.borders) as BorderKey[]).filter((k) => a.borders[k] === false).map((k) => `ap-flat-${k}`);
  const fonts: string[] = [];
  for (const { slot, cssVar } of FONT_SLOTS) {
    const f = FONTS.find((x) => x.id === a.fonts[slot]);
    if (!f) continue;
    body[cssVar] = f.stack;
    if (f.google) fonts.push(`https://fonts.googleapis.com/css2?family=${f.google}&display=swap`);
  }
  let bg = a.background.kind;
  if (bg === "image" && a.background.image) body["--bg-image"] = `url("${a.background.image}")`;
  else if (bg === "image") bg = "mesh";
  // The default theme with default contrast sets no colours at all, so the stylesheet's own look stays untouched.
  const t = themeById(a, a.theme);
  let light: Palette = {};
  let dark: Palette = {};
  if (t.id !== "lumio" || t.custom) {
    light = paletteVars(t.light, "light", a.contrast);
    dark = paletteVars(t.dark, "dark", a.contrast);
  } else if (a.contrast !== "default") {
    light = lineVars(t.light["--text"], "light", a.contrast);
    dark = lineVars(t.dark["--text"], "dark", a.contrast);
  }
  return { root, body, light, dark, cls, bg, fonts: Array.from(new Set(fonts)) };
}

// --- store, cache and sync ------------------------------------------------------------------------------------------

const CACHE_KEY = "lumio.appearance.v1";
export const THEME_MODE_KEY = "lumio.theme"; // same key the app shell has always used ("light" | "dark", now also "auto")
export const THEME_EVENT = "lumio-theme-change";

type Cache = { owner?: string; settings: Appearance; updated_at?: string | null; dirty?: boolean; applied: Compiled };

function normalise(raw: Partial<Appearance> | undefined | null): Appearance {
  const r = raw || {};
  return {
    ...DEFAULT_APPEARANCE,
    ...r,
    borders: { ...DEFAULT_APPEARANCE.borders, ...(r.borders || {}) },
    fonts: { ...(r.fonts || {}) },
    // "classic" was the default before the Lumio look: people on it get the new default, and themes built on it keep
    // the colours they were built from.
    theme: !r.theme || r.theme === "classic" ? "lumio" : r.theme,
    custom_themes: (Array.isArray(r.custom_themes) ? r.custom_themes : []).map((c) => (c.base === "classic" ? { ...c, base: "classic-blue" } : c)),
    background: r.background && r.background.kind ? r.background : DEFAULT_APPEARANCE.background,
  };
}

function readCache(): Cache {
  try {
    const raw = window.localStorage.getItem(CACHE_KEY);
    if (raw) {
      const c = JSON.parse(raw) as Cache;
      return { ...c, settings: normalise(c.settings) };
    }
  } catch {
    /* private mode or bad JSON: defaults */
  }
  const settings = normalise({ mode: storedMode() });
  return { settings, applied: compile(settings) };
}

let cache: Cache | null = null;
const listeners = new Set<() => void>();
let saveTimer: number | undefined;

function current(): Cache {
  if (!cache) cache = readCache();
  return cache;
}

function writeCache() {
  try {
    window.localStorage.setItem(CACHE_KEY, JSON.stringify(current()));
  } catch {
    // Too big for this browser's storage (a large picture): keep everything but the picture, which the API still has.
    try {
      const c = current();
      const slim = { ...c, applied: { ...c.applied, body: { ...c.applied.body } } };
      delete slim.applied.body["--bg-image"];
      window.localStorage.setItem(CACHE_KEY, JSON.stringify(slim));
    } catch {
      /* ignore */
    }
  }
}

function paintNow() {
  const fn = (window as unknown as { __lumioApplyAppearance?: (c: Compiled) => void }).__lumioApplyAppearance;
  if (fn) fn(current().applied);
}

function storedMode(): Mode {
  try {
    const v = window.localStorage.getItem(THEME_MODE_KEY);
    return v === "light" || v === "auto" ? v : "dark";
  } catch {
    return "dark";
  }
}

/** The mode the app should show now: auto follows the system setting. */
export function resolvedMode(): "light" | "dark" {
  const m = storedMode();
  if (m !== "auto") return m;
  return window.matchMedia?.("(prefers-color-scheme: dark)").matches ? "dark" : "light";
}

function setStoredMode(mode: Mode) {
  try {
    if (window.localStorage.getItem(THEME_MODE_KEY) === mode) return;
    window.localStorage.setItem(THEME_MODE_KEY, mode);
  } catch {
    /* ignore */
  }
  window.dispatchEvent(new CustomEvent(THEME_EVENT));
}

function commit(settings: Appearance, opts: { dirty: boolean; updated_at?: string | null; owner?: string }) {
  const c = current();
  cache = {
    ...c,
    settings,
    applied: compile(settings),
    dirty: opts.dirty,
    updated_at: opts.updated_at === undefined ? c.updated_at : opts.updated_at,
    owner: opts.owner || c.owner,
  };
  writeCache();
  paintNow();
  setStoredMode(settings.mode);
  listeners.forEach((l) => l());
}

export function getAppearance(): Appearance {
  return current().settings;
}

/** Change settings: applied at once everywhere, cached, and saved to the API shortly after. */
export function updateAppearance(change: Partial<Appearance> | ((a: Appearance) => Appearance)) {
  const prev = current().settings;
  const next = normalise(typeof change === "function" ? change(prev) : { ...prev, ...change });
  commit(next, { dirty: true });
  window.clearTimeout(saveTimer);
  saveTimer = window.setTimeout(pushNow, 700);
}

export function setThemeMode(mode: Mode) {
  updateAppearance({ mode });
}

type ServerReply = { user_id: string; settings: Partial<Appearance>; updated_at: string | null };
let saveError = "";
export function appearanceSaveError() {
  return saveError;
}

async function pushNow() {
  const c = current();
  try {
    const res = await fetch("/api/me/appearance", {
      method: "PUT",
      credentials: "include",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ settings: c.settings }),
    });
    const data = (await res.json().catch(() => ({}))) as ServerReply & { detail?: string };
    if (!res.ok) {
      saveError = typeof data.detail === "string" ? data.detail : "Your appearance settings could not be saved. They still apply on this device.";
    } else {
      saveError = "";
      // Only clear "dirty" when nothing changed while the request was in flight.
      if (current().settings === c.settings) cache = { ...current(), dirty: false, updated_at: data.updated_at, owner: data.user_id };
      else cache = { ...current(), owner: data.user_id };
      writeCache();
    }
  } catch {
    saveError = "You are offline. Your appearance settings apply on this device and will be saved when you are back.";
  }
  listeners.forEach((l) => l());
}

let synced = false;
/** Once per page load in the app: the server copy wins when it is newer, or when the cache belongs to someone else. */
export async function syncAppearance() {
  if (synced) return;
  synced = true;
  let data: ServerReply;
  try {
    const res = await fetch("/api/me/appearance", { credentials: "include" });
    if (!res.ok) return;
    data = (await res.json()) as ServerReply;
  } catch {
    return;
  }
  const c = current();
  const hasServer = Boolean(data.updated_at);
  const otherUser = Boolean(c.owner && c.owner !== data.user_id);
  if (otherUser) {
    commit(hasServer ? normalise(data.settings) : normalise({ mode: storedMode() }), { dirty: false, updated_at: data.updated_at, owner: data.user_id });
  } else if (hasServer && (!c.updated_at || (data.updated_at as string) > c.updated_at) && !c.dirty) {
    commit(normalise(data.settings), { dirty: false, updated_at: data.updated_at, owner: data.user_id });
  } else {
    cache = { ...c, owner: data.user_id };
    writeCache();
    if (c.dirty || !hasServer) {
      if (c.dirty) void pushNow();
    }
  }
}

/** React: the current settings, re-rendered on every change. */
export function useAppearance(): Appearance {
  const [a, setA] = useState<Appearance>(DEFAULT_APPEARANCE);
  useEffect(() => {
    const on = () => setA(current().settings);
    on();
    listeners.add(on);
    return () => {
      listeners.delete(on);
    };
  }, []);
  return a;
}

// --- theme editing ----------------------------------------------------------------------------------------------

/** Change one colour of the theme in use. Editing a preset saves the change as a new custom theme. */
export function setThemeColour(mode: "light" | "dark", cssVar: string, hex: string) {
  updateAppearance((a) => {
    const t = themeById(a, a.theme);
    if (t.custom) {
      return {
        ...a,
        custom_themes: a.custom_themes.map((c) => (c.id === t.id ? { ...c, [mode]: { ...c[mode], [cssVar]: hex.toLowerCase() } } : c)),
      };
    }
    const id = `custom-${Date.now().toString(36)}`;
    const n = a.custom_themes.filter((c) => c.base === t.id).length + 1;
    const theme: CustomTheme = { id, name: `${t.name} custom${n > 1 ? ` ${n}` : ""}`, base: t.id, light: {}, dark: {} };
    theme[mode] = { [cssVar]: hex.toLowerCase() };
    return { ...a, theme: id, custom_themes: [...a.custom_themes, theme] };
  });
}

export function renameTheme(id: string, name: string) {
  updateAppearance((a) => ({ ...a, custom_themes: a.custom_themes.map((c) => (c.id === id ? { ...c, name: name.slice(0, 40) } : c)) }));
}

export function deleteTheme(id: string) {
  updateAppearance((a) => {
    const gone = a.custom_themes.find((c) => c.id === id);
    return { ...a, theme: a.theme === id ? gone?.base || "lumio" : a.theme, custom_themes: a.custom_themes.filter((c) => c.id !== id) };
  });
}

/** A picture for the background, shrunk so it saves quickly (a JPEG data URL, at most ~1.5 MB). */
export async function pictureToDataUrl(file: File): Promise<string> {
  const url = URL.createObjectURL(file);
  try {
    const img = await new Promise<HTMLImageElement>((ok, fail) => {
      const i = new Image();
      i.onload = () => ok(i);
      i.onerror = () => fail(new Error("That file could not be read as a picture."));
      i.src = url;
    });
    for (const [max, q] of [
      [1920, 0.82],
      [1440, 0.72],
      [1024, 0.65],
    ] as const) {
      const scale = Math.min(1, max / Math.max(img.width, img.height));
      const canvas = document.createElement("canvas");
      canvas.width = Math.max(1, Math.round(img.width * scale));
      canvas.height = Math.max(1, Math.round(img.height * scale));
      canvas.getContext("2d")?.drawImage(img, 0, 0, canvas.width, canvas.height);
      const data = canvas.toDataURL("image/jpeg", q);
      if (data.length < 1_500_000) return data;
    }
    throw new Error("That picture is too large. Try a smaller one.");
  } finally {
    URL.revokeObjectURL(url);
  }
}
