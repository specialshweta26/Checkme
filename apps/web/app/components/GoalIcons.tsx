import type { ReactNode } from "react";

// Icons for goals and health. Same grid and stroke as ProfileIcons, currentColor.

type P = { size?: number };

function Svg({ size = 20, children }: P & { children: ReactNode }) {
  return (
    <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden>
      {children}
    </svg>
  );
}

export const IconTarget = (p: P) => <Svg {...p}><circle cx="12" cy="12" r="8.5" /><circle cx="12" cy="12" r="4.5" /><path d="M12 12h.01" /></Svg>;
export const IconPulse = (p: P) => <Svg {...p}><path d="M12 20S4 15.4 4 9.6A4.4 4.4 0 0 1 12 7a4.4 4.4 0 0 1 8 2.6C20 15.4 12 20 12 20Z" /><path d="M4.5 12H9l1.5-2.5L13 14l1.4-2h5" /></Svg>;
const IconPeople = (p: P) => <Svg {...p}><circle cx="9" cy="8.5" r="3.2" /><path d="M3.5 19a5.5 5.5 0 0 1 11 0M15.5 5.6a3.2 3.2 0 0 1 0 5.8M17 14a5.5 5.5 0 0 1 3.5 5" /></Svg>;
const IconMoney = (p: P) => <Svg {...p}><path d="M4 7.5h14.5A1.5 1.5 0 0 1 20 9v9a1.5 1.5 0 0 1-1.5 1.5h-13A1.5 1.5 0 0 1 4 18V7.5Zm0 0A2 2 0 0 1 5.5 5L16 4v3.5" /><path d="M16 13.5h.01" /></Svg>;
const IconCareer = (p: P) => <Svg {...p}><rect x="3.5" y="7.5" width="17" height="12" rx="2" /><path d="M9 7.5V6a1.5 1.5 0 0 1 1.5-1.5h3A1.5 1.5 0 0 1 15 6v1.5M3.5 12.5c5 2.4 12 2.4 17 0" /></Svg>;
const IconInterests = (p: P) => <Svg {...p}><path d="M12 6.5C10 5 7 4.5 4 5v13c3-.5 6 0 8 1.5 2-1.5 5-2 8-1.5V5c-3-.5-6 0-8 1.5Zm0 0V19" /></Svg>;
const IconProductivity = (p: P) => <Svg {...p}><path d="M13 3 5 13.5h6L10 21l8-10.5h-6L13 3Z" /></Svg>;
const IconSpark = (p: P) => <Svg {...p}><path d="M12 4l1.8 5.2L19 11l-5.2 1.8L12 18l-1.8-5.2L5 11l5.2-1.8L12 4ZM18.5 16.5v3M17 18h3" /></Svg>;
export const IconBellSmall = (p: P) => <Svg {...p}><path d="M6 16.5V11a6 6 0 0 1 12 0v5.5l1.5 1.5h-15L6 16.5ZM10 20.5h4" /></Svg>;
export const IconRepeat = (p: P) => <Svg {...p}><path d="M5 11a7 7 0 0 1 12-4l2 2M19 13a7 7 0 0 1-12 4l-2-2M19 4.5V9h-4.5M5 19.5V15h4.5" /></Svg>;
export const IconCalendarSmall = (p: P) => <Svg {...p}><rect x="4" y="5.5" width="16" height="14.5" rx="2" /><path d="M4 10h16M8.5 3.5v4M15.5 3.5v4" /></Svg>;
export const IconTalk = (p: P) => <Svg {...p}><path d="M5 5.5h14A1.5 1.5 0 0 1 20.5 7v8.5A1.5 1.5 0 0 1 19 17h-7l-4.5 3.5V17H5a1.5 1.5 0 0 1-1.5-1.5V7A1.5 1.5 0 0 1 5 5.5Z" /></Svg>;
export const IconFlame = (p: P) => <Svg {...p}><path d="M12 3c.5 3.5 5.5 5.5 5.5 11a5.5 5.5 0 0 1-11 0c0-2 1-3.5 2.2-4.6.2 1.6 1 2.4 1.8 2.6C10 9 10.5 5.5 12 3Z" /></Svg>;
export const IconPhone = (p: P) => <Svg {...p}><rect x="7" y="3" width="10" height="18" rx="2.2" /><path d="M11 18h2" /></Svg>;
export const IconCheck = (p: P) => <Svg {...p}><path d="m5 12.5 4.5 4.5L19 7.5" /></Svg>;

export const AREAS: { name: string; hint: string; hue: number; Icon: (p: P) => ReactNode }[] = [
  { name: "Health", hint: "Move, sleep, eat well", hue: 350, Icon: IconPulse },
  { name: "Relationships", hint: "Time for your people", hue: 28, Icon: IconPeople },
  { name: "Finance", hint: "Save, spend, plan", hue: 150, Icon: IconMoney },
  { name: "Career", hint: "Grow at work", hue: 215, Icon: IconCareer },
  { name: "Interests", hint: "Learn and make things", hue: 275, Icon: IconInterests },
  { name: "Productivity", hint: "Get the right things done", hue: 45, Icon: IconProductivity },
  { name: "Something else", hint: "Tell me in your words", hue: 190, Icon: IconSpark },
];

/** The colour and drawing for a goal: its area's when it has one of these, else its own steady colour. */
export function look(text: string, category = "") {
  const area = AREAS.find((a) => a.name.toLowerCase() === category.trim().toLowerCase());
  if (area) return { hue: area.hue, Icon: area.Icon };
  let n = 7;
  for (const ch of text) n = (n * 31 + ch.charCodeAt(0)) % 360;
  return { hue: n, Icon: IconTarget };
}
