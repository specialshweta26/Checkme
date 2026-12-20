"use client";

import { useEffect, useRef, useState } from "react";
import { AppShell } from "../components/AppShell";
import { Select } from "../components/Select";
import { SaveStatus, Segmented, SettingsCard, useSignedIn } from "../components/SettingsControls";
import {
  COLOUR_GROUPS,
  FONT_SLOTS,
  FONTS,
  PRESETS,
  THEME_EVENT,
  deleteTheme,
  pictureToDataUrl,
  renameTheme,
  resolvedMode,
  setThemeColour,
  themeById,
  updateAppearance,
  useAppearance,
  type BgKind,
  type Mode,
  type Palette,
} from "../appearance";

// Theme Studio (docs/APPEARANCE.md): pick a preset or custom theme, edit its colours for the mode on screen, choose
// fonts and the background. Editing a preset saves the change as a new custom theme, so presets never change.

function Preview({ p }: { p: Palette }) {
  return (
    <span className="ts-preview" style={{ background: p["--bg"] }} aria-hidden>
      <span className="ts-dot-surface" style={{ background: p["--surface"], borderColor: p["--text"] + "22" }} />
      <span className="ts-pill" style={{ background: p["--text"] }} />
      <span className="ts-pill short" style={{ background: p["--muted"] }} />
      <span className="ts-dot-accent" style={{ background: p["--accent"] }} />
    </span>
  );
}

function HexField({ value, onChange, label }: { value: string; onChange: (hex: string) => void; label: string }) {
  const [draft, setDraft] = useState(value);
  useEffect(() => setDraft(value), [value]);
  return (
    <input
      className="ts-hex"
      aria-label={`${label} hex value`}
      value={draft}
      spellCheck={false}
      maxLength={7}
      onChange={(e) => {
        const v = e.target.value.trim();
        setDraft(v);
        const hex = v.startsWith("#") ? v : `#${v}`;
        if (/^#[0-9a-f]{6}$/i.test(hex)) onChange(hex);
      }}
      onBlur={() => setDraft(value)}
    />
  );
}

export default function ThemeStudioPage() {
  const me = useSignedIn();
  const a = useAppearance();
  const [shown, setShown] = useState<"light" | "dark">("dark");
  const [busy, setBusy] = useState("");
  const [err, setErr] = useState("");
  const file = useRef<HTMLInputElement>(null);

  useEffect(() => {
    const read = () => setShown(resolvedMode());
    read();
    const media = window.matchMedia?.("(prefers-color-scheme: dark)");
    window.addEventListener(THEME_EVENT, read);
    media?.addEventListener?.("change", read);
    return () => {
      window.removeEventListener(THEME_EVENT, read);
      media?.removeEventListener?.("change", read);
    };
  }, [a.mode]);

  const active = themeById(a, a.theme);
  const colours = active[shown];
  const cards = [...PRESETS.map((p) => ({ ...p, custom: false })), ...a.custom_themes.map((c) => themeById(a, c.id))];

  async function choosePicture(f: File | undefined) {
    if (!f) return;
    setErr("");
    setBusy("Preparing your picture…");
    try {
      const image = await pictureToDataUrl(f);
      updateAppearance({ background: { kind: "image", image } });
    } catch (e) {
      setErr(e instanceof Error ? e.message : "That picture could not be used.");
    } finally {
      setBusy("");
      if (file.current) file.current.value = "";
    }
  }

  function setBackground(kind: BgKind) {
    if (kind === "image" && !a.background.image) {
      file.current?.click();
      return;
    }
    updateAppearance({ background: { ...a.background, kind } });
  }

  return (
    <AppShell me={me} current="theme">
      <div className="page ap-page ts-page">
        <div className="page-hero">
          <div>
            <h1>Theme Studio</h1>
            <p className="muted">Fully customize colours and fonts, or pick a preset theme.</p>
          </div>
        </div>
        <SaveStatus />

        <SettingsCard>
          <div className="ts-themes-head">
            <h2 className="ap-card-title">Themes</h2>
            <Segmented<Mode>
              label="Colour mode"
              value={a.mode}
              onChange={(mode) => updateAppearance({ mode })}
              options={[
                ["light", "Light"],
                ["dark", "Dark"],
                ["auto", "Auto"],
              ]}
            />
          </div>
          <div className="ts-grid" role="radiogroup" aria-label="Theme">
            {cards.map((t) => {
              const on = a.theme === t.id;
              return (
                <div key={t.id} className={`ts-theme${on ? " on" : ""}`}>
                  <button type="button" role="radio" aria-checked={on} className="ts-theme-pick" onClick={() => updateAppearance({ theme: t.id })}>
                    <Preview p={t[shown]} />
                    <span className="ts-theme-name">
                      {t.name}
                      {t.custom ? <span className="ts-badge">Custom</span> : null}
                    </span>
                  </button>
                  {t.custom ? (
                    <button type="button" className="ts-theme-delete" aria-label={`Delete ${t.name}`} title="Delete this theme" onClick={() => deleteTheme(t.id)}>
                      ×
                    </button>
                  ) : null}
                </div>
              );
            })}
          </div>
          {active.custom ? (
            <label className="ts-rename">
              <span>Theme name</span>
              <input className="field" value={active.name} maxLength={40} onChange={(e) => renameTheme(active.id, e.target.value)} />
            </label>
          ) : null}
        </SettingsCard>

        <p className="ts-note muted">
          Editing a preset automatically saves your changes as a new custom theme. You are editing the <strong>{shown}</strong> colours of{" "}
          <strong>{active.name}</strong>
          {a.mode === "auto" ? " (Auto follows your system setting)" : ""}.
        </p>

        <div className="ts-columns">
          <div className="ts-col">
            {COLOUR_GROUPS.map((group) => (
              <SettingsCard key={group.title} title={group.title}>
                <div className="ts-colours">
                  {group.rows.map(([cssVar, label]) => {
                    const hex = colours[cssVar] || "#000000";
                    return (
                      <div key={cssVar} className="ts-colour">
                        <label className="ts-swatch" style={{ background: hex }} title={`Pick ${label}`}>
                          <input type="color" aria-label={`${label} colour`} value={hex} onChange={(e) => setThemeColour(shown, cssVar, e.target.value)} />
                        </label>
                        <span className="ts-colour-name">{label}</span>
                        <HexField label={label} value={hex} onChange={(v) => setThemeColour(shown, cssVar, v)} />
                        <code className="ts-var">{cssVar}</code>
                      </div>
                    );
                  })}
                </div>
              </SettingsCard>
            ))}
          </div>

          <div className="ts-col">
            <SettingsCard title="Fonts">
              <div className="ts-fonts">
                {FONT_SLOTS.map(({ slot, label, kinds }) => (
                  <div key={slot} className="ts-font">
                    <span>{label}</span>
                    <Select
                      label={`${label} font`}
                      value={a.fonts[slot] || ""}
                      onChange={(v) => updateAppearance((cur) => ({ ...cur, fonts: { ...cur.fonts, [slot]: v || undefined } }))}
                      options={[{ value: "", label: "Current" }, ...FONTS.filter((f) => kinds.includes(f.kind)).map((f) => ({ value: f.id, label: f.label }))]}
                    />
                  </div>
                ))}
              </div>
            </SettingsCard>

            <SettingsCard title="Background" hint="Mesh shows the animated gradient; Solid uses a flat background; Image paints your own.">
              <Segmented<BgKind>
                label="Background"
                value={a.background.kind}
                onChange={setBackground}
                options={[
                  ["mesh", "Mesh"],
                  ["solid", "Solid"],
                  ["image", "Image"],
                ]}
              />
              <input ref={file} type="file" accept="image/png,image/jpeg,image/webp,image/gif" hidden onChange={(e) => choosePicture(e.target.files?.[0])} />
              {a.background.kind === "image" || a.background.image ? (
                <div className="ts-picture">
                  {a.background.image ? <span className="ts-picture-thumb" style={{ backgroundImage: `url("${a.background.image}")` }} aria-label="Your background picture" role="img" /> : null}
                  <div className="row">
                    <button type="button" className="btn secondary" onClick={() => file.current?.click()}>
                      {a.background.image ? "Change picture" : "Choose picture"}
                    </button>
                    {a.background.image ? (
                      <button type="button" className="btn secondary" onClick={() => updateAppearance({ background: { kind: a.background.kind === "image" ? "mesh" : a.background.kind } })}>
                        Remove picture
                      </button>
                    ) : null}
                  </div>
                </div>
              ) : null}
              {busy ? <p className="muted">{busy}</p> : null}
              {err ? <p className="err">{err}</p> : null}
            </SettingsCard>

            <div className="ap-foot">
              <button type="button" className="btn secondary" onClick={() => updateAppearance({ theme: "classic", fonts: {}, background: { kind: "mesh" } })}>
                Back to Lumio's default look
              </button>
            </div>
          </div>
        </div>
      </div>
    </AppShell>
  );
}
