"use client";

import { useState } from "react";
import { AppShell } from "../components/AppShell";
import { SaveStatus, Segmented, SettingsCard, SettingsRow, Switch, useSignedIn } from "../components/SettingsControls";
import { SIZE_MAX, SIZE_MIN, TEXT_SIZES, updateAppearance, useAppearance, type BorderKey, type Contrast, type Radius } from "../appearance";

// Appearance (docs/APPEARANCE.md): text size, corner rounding, border contrast and which borders show. Every change
// applies at once to the whole app and is saved to the user's account.

const BORDERS: [BorderKey, string, string][] = [
  ["cards", "Cards & panels", "Settings cards, grouped sections and panels"],
  ["controls", "Form controls", "Text fields, text boxes and dropdowns"],
  ["dividers", "Row dividers", "Hairlines between rows in lists"],
  ["frame", "Window frame", "The edge around the main content area"],
];

export default function AppearancePage() {
  const me = useSignedIn();
  const a = useAppearance();
  const setSize = (n: number) => {
    if (!Number.isFinite(n)) return;
    updateAppearance({ size: Math.min(SIZE_MAX, Math.max(SIZE_MIN, Math.round(n))) });
  };
  // The number box keeps what is typed until it is a whole size in range (typing "20" passes through "2").
  const [draft, setDraft] = useState<string | null>(null);
  const pct = ((a.size - SIZE_MIN) / (SIZE_MAX - SIZE_MIN)) * 100;

  return (
    <AppShell me={me} current="appearance">
      <div className="page ap-page">
        <div className="page-hero">
          <div>
            <h1>Appearance</h1>
            <p className="muted">Text size, corners and borders</p>
          </div>
        </div>
        <SaveStatus />

        <SettingsCard title="Text size">
          <div className="ap-sizes" role="radiogroup" aria-label="Text size">
            {TEXT_SIZES.map(([label, px]) => (
              <button key={label} type="button" role="radio" aria-checked={a.size === px} className={`ap-size${a.size === px ? " on" : ""}`} onClick={() => setSize(px)}>
                <span className="ap-size-aa" style={{ fontSize: px + 2 }}>
                  Aa
                </span>
                <span>{label}</span>
              </button>
            ))}
          </div>
          <div className="ap-custom-size">
            <div className="ap-custom-head">
              <label htmlFor="ap-size-num">Custom size</label>
              <span className="ap-num">
                <input
                  id="ap-size-num"
                  className="field"
                  type="number"
                  min={SIZE_MIN}
                  max={SIZE_MAX}
                  value={draft ?? String(a.size)}
                  onChange={(e) => {
                    setDraft(e.target.value);
                    const n = e.target.valueAsNumber;
                    if (Number.isInteger(n) && n >= SIZE_MIN && n <= SIZE_MAX) setSize(n);
                  }}
                  onBlur={(e) => {
                    setSize(e.target.valueAsNumber);
                    setDraft(null);
                  }}
                  onKeyDown={(e) => {
                    if (e.key === "Enter") (e.target as HTMLInputElement).blur();
                  }}
                />
                <span className="ap-num-unit">
                  px
                  <small>
                    {SIZE_MIN}–{SIZE_MAX}
                  </small>
                </span>
              </span>
            </div>
            <input
              className="ap-range"
              type="range"
              min={SIZE_MIN}
              max={SIZE_MAX}
              step={1}
              value={a.size}
              aria-label="Custom text size in pixels"
              style={{ ["--fill" as string]: `${pct}%` }}
              onChange={(e) => {
                setDraft(null);
                setSize(e.target.valueAsNumber);
              }}
            />
            <div className="ap-range-ends">
              <span>{SIZE_MIN}px</span>
              <span>{SIZE_MAX}px</span>
            </div>
          </div>
        </SettingsCard>

        <SettingsCard title="Borders & corners">
          <SettingsRow label="Corner rounding" hint="How rounded cards, buttons and fields are">
            <Segmented<Radius>
              label="Corner rounding"
              value={a.radius}
              onChange={(radius) => updateAppearance({ radius })}
              options={[
                ["none", "None"],
                ["subtle", "Subtle"],
                ["default", "Default"],
                ["round", "Round"],
              ]}
            />
          </SettingsRow>
          <SettingsRow label="Border contrast" hint="How visible borders and dividers are against the background">
            <Segmented<Contrast>
              label="Border contrast"
              value={a.contrast}
              onChange={(contrast) => updateAppearance({ contrast })}
              options={[
                ["subtle", "Subtle"],
                ["default", "Default"],
                ["strong", "Strong"],
              ]}
            />
          </SettingsRow>
        </SettingsCard>

        <SettingsCard title="Show borders on" hint="Turn borders off for areas you prefer flat.">
          {BORDERS.map(([key, label, hint]) => (
            <SettingsRow key={key} label={label} hint={hint}>
              <Switch label={label} on={a.borders[key]} onChange={(on) => updateAppearance((cur) => ({ ...cur, borders: { ...cur.borders, [key]: on } }))} />
            </SettingsRow>
          ))}
        </SettingsCard>

        <div className="ap-foot">
          <button type="button" className="btn secondary" onClick={() => updateAppearance({ size: 16, radius: "default", contrast: "default", borders: { cards: true, controls: true, dividers: true, frame: true } })}>
            Reset to defaults
          </button>
        </div>
      </div>
    </AppShell>
  );
}
