# Appearance and Theme Studio

Two settings pages, in the profile menu under **Appearance** and on the Profile page:

- **Appearance** (`/appearance`): text size (Small 14, Medium 16, Large 18, Extra large 20, or any size from 12 to
  28px), corner rounding (None, Subtle, Default, Round), border contrast (Subtle, Default, Strong), and switches for
  borders on cards and panels, form controls, row dividers and the window frame.
- **Theme Studio** (`/theme-studio`): preset themes (Lumio, Classic blue, Ocean, Sepia, Forest, Midnight, Blossom), Light, Dark or
  Auto mode, every theme colour for the mode on screen, fonts for titles, headings, body, monospace and serif, and the
  background (Mesh, Solid or your own picture). Editing a preset never changes it: the first edit saves a new custom
  theme (renamable, deletable) and further edits change that one.

Lumio is the default. With it and default settings nothing is overridden, so the stylesheet's own values apply unchanged.
Classic blue is the look Lumio had before. A saved `classic` theme, the old default, now opens as Lumio; a custom theme
built on it keeps Classic blue as its base (`normalise` in `appearance.ts`). Other themes derive the fill, sun, tint and
user-bubble colours from their own accent (`paletteVars`).

## How it applies

Everything is CSS custom properties, classes and one attribute at the root, so every page restyles live:

| Setting | Applied as |
| --- | --- |
| Text size | `font-size` on `<html>`; every font size in `globals.css` is in `rem` (16px = the old size) |
| Corner rounding | `--radius-k` on `<html>` (0, 0.5, 1, 1.5); radii are `calc(Npx * var(--radius-k, 1))` |
| Border contrast | `--line`, `--line-strong`, `--field-border(-hover)` from the text colour, more or less opaque |
| Borders off | `html.ap-flat-cards`, `ap-flat-controls`, `ap-flat-dividers`, `ap-flat-frame` |
| Theme colours | the palette and what derives from it (accent hover, soft fills, focus ring, status text) on `<body>`, one set per mode |
| Fonts | `--font-title`, `--font-heading`, `--font-ui`, `--font-mono`, `--font-display`; Google Fonts loaded on demand |
| Background | `html[data-bg]` = mesh, solid or image; the mesh is `body::after` (theme-coloured, drifting, still when reduced motion is on), the picture is `--bg-image` |

Colours go on `<body>` because dark mode is `body.app-dark`; a MutationObserver swaps the light and dark sets when
that class changes. Mode stays in `localStorage["lumio.theme"]` (now also `auto`), which the app shell already used.

## Saving, and no flash

- Per user on the API: `GET /api/me/appearance` and `PUT /api/me/appearance` (`users.appearance`, JSONB). The API keeps
  only well-formed values (`app/account/appearance.py`); a background picture is a JPEG data URL the app shrinks first
  (refused over ~1.5 MB). Tests: `apps/api/tests/test_appearance.py`.
- Cached in `localStorage["lumio.appearance.v1"]` with the compiled variables. `app/appearance-boot.ts` runs at the top
  of `<body>` and paints that cache before the first frame.
- On each app load the server copy wins when it is newer or the cache belongs to another user (the reply carries
  `user_id`), so one person's look never carries over to the next person on the same computer. Changes are saved
  0.7s after the last edit; if saving fails they still apply on this device and are retried on the next load.

Code: `apps/web/app/appearance.ts` (presets, compile, store, sync), `appearance/page.tsx`, `theme-studio/page.tsx`,
`components/SettingsControls.tsx`.
