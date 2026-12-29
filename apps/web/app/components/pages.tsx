import type { ReactElement } from "react";
import { IconPulse, IconTarget } from "./GoalIcons";
import { IconApi, IconArtifact, IconData, IconGauge, IconKnow, IconModel, IconPlugSm, IconQuality, IconRoutines, IconRuns, IconSkills, IconVault, IconWorkflows } from "./ProfileIcons";

// Every page's name and icon, in one place: the sidebar, the Profile menu, the phone's top bar and the page's own title
// all read them from here, so they can't drift apart (docs/DESIGN.md "Pages").

type P = { size?: number };
export type PageIcon = (p: P) => ReactElement;

const draw = (body: ReactElement): PageIcon => function Icon({ size = 16 }: P) {
  return (
    <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden>
      {body}
    </svg>
  );
};

const IconDigest = draw(<path d="M7.5 13.5a4.5 4.5 0 1 1 9 0M12 3v2.5M3.5 13.5H5M19 13.5h1.5M5.9 7.4 7 8.5M18.1 7.4 17 8.5M4 17h16M7 20.5h10" />);
const IconTalk = draw(<path d="M6 16.5 4 20l4.2-1.4A8 8 0 1 0 6 16.5Z" />);
const IconIdeas = draw(<path d="M9 17c0-3-3.5-4-3.5-8.500a6.5 6.5 0 0 1 13 0C18.5 13 15 14 15 17H9ZM9.5 20.500h5" />);
const IconInbox = draw(<><path d="M4 7.5h16v10H4v-10Z" /><path d="M4 13h4.2l1.3 2h5l1.3-2H20" /></>);
const IconApprovals = draw(<><path d="M12 3.5 5 6.3v5.2c0 4.3 2.9 7.6 7 9 4.1-1.4 7-4.7 7-9V6.300l-7-2.800Z" /><path d="m8.8 12 2.2 2.2 4.2-4.4" /></>);
const IconMeetings = draw(<><rect x="9" y="3" width="6" height="11" rx="3" /><path d="M5.5 11a6.5 6.5 0 0 0 13 0M12 17.5V21M8.5 21h7" /></>);
const IconComputer = draw(<><rect x="3.5" y="4.5" width="17" height="12" rx="2" /><path d="M8 20h8M12 16.5V20" /></>);
const IconAppearance = draw(<path d="M4 19 9.5 5h1L16 19M6.2 14h7.6M17 11.5h3.5M18.75 9.75v3.5" />);
const IconPalette = draw(<><path d="M12 3.5a8.5 8.5 0 1 0 0 17c1.2 0 1.8-.8 1.8-1.7 0-1.3-1.1-1.6-1.1-2.7 0-1 .8-1.6 1.8-1.6h2c2.2 0 4-1.6 4-4 0-3.9-3.8-7-8.5-7Z" /><path d="M7.8 11h.01M10.5 7.5h.01M14.8 7.8h.01" strokeWidth="2.4" /></>);
const IconTeams = draw(<><circle cx="9" cy="8.5" r="3.2" /><path d="M3.5 19a5.5 5.5 0 0 1 11 0M15.5 5.6a3.2 3.2 0 0 1 0 5.8M17 14a5.5 5.5 0 0 1 3.5 5" /></>);
const IconBook = draw(<path d="M12 6.5C10 5 7 4.5 4 5v13c3-.5 6 0 8 1.5 2-1.5 5-2 8-1.5V5c-3-.5-6 0-8 1.5Zm0 0V19" />);
const IconCard = draw(<><rect x="3.5" y="5.5" width="17" height="13" rx="2" /><path d="M3.5 10h17M7 14.500h4" /></>);
const IconPerson = draw(<><circle cx="12" cy="8.5" r="3.7" /><path d="M5 20a7 7 0 0 1 14 0" /></>);
const IconAuto = draw(<path d="M4 9h12l-3-3M20 15H8l3 3" />);
export { IconAuto };
const IconAdmin = draw(<><path d="M4 7h9M17 7h3M4 17h3M11 17h9" /><circle cx="15" cy="7" r="2" /><circle cx="9" cy="17" r="2" /></>);

const page = (title: string, href: string, Icon: PageIcon) => ({ title, href, Icon });

export const PAGES = {
  digest: page("Daily Digest", "/digest", IconDigest),
  chat: page("Chat", "/chat", IconTalk),
  ideas: page("Ideas", "/ideas", IconIdeas),
  goals: page("Goals", "/goals", IconTarget),
  inbox: page("Inbox", "/inbox", IconInbox),
  needs: page("Needs you", "/needs", IconApprovals),
  meetings: page("Meetings", "/meetings", IconMeetings),
  connectors: page("Connectors", "/connectors", IconPlugSm),
  profile: page("Profile", "/profile", IconPerson),
  health: page("Health", "/health", IconPulse),
  memory: page("What I know", "/memory", IconKnow),
  routines: page("Routines", "/routines", IconRoutines),
  tasks: page("Routines", "/routines", IconRoutines),
  workflows: page("Workflows", "/workflows", IconWorkflows),
  apis: page("API connections", "/api-connections", IconApi),
  knowledge: page("Memory and knowledge", "/knowledge", IconBook),
  quality: page("Quality", "/quality", IconQuality),
  skills: page("Skills", "/skills", IconSkills),
  teams: page("Teams", "/teams", IconTeams),
  artifacts: page("Artifacts", "/artifacts", IconArtifact),
  runs: page("Saved runs", "/runs", IconRuns),
  vault: page("Vault", "/vault", IconVault),
  models: page("Models and keys", "/models", IconModel),
  sandbox: page("Sandbox and your computer", "/sandbox", IconComputer),
  usage: page("Usage and cost", "/usage", IconGauge),
  billing: page("Plan and billing", "/billing", IconCard),
  account: page("Your data", "/account", IconData),
  appearance: page("Appearance", "/appearance", IconAppearance),
  theme: page("Theme Studio", "/theme-studio", IconPalette),
  admin: page("Admin console", "/admin", IconAdmin),
};
export type Nav = keyof typeof PAGES;

/** What runs by itself, under one name in the menu; each page links to the other (components/PageHead.tsx). */
export const AUTOMATIONS: Nav[] = ["workflows", "routines"];

/** The Profile menu, group by group. */
export const PROFILE_GROUPS: [string, Nav[]][] = [
  ["Your workspace", ["connectors", "health", "memory", "skills", "knowledge", "apis", "teams", "artifacts", "runs", "quality"]],
  ["Account", ["vault", "models", "sandbox", "usage", "billing", "account"]],
  ["Appearance", ["appearance", "theme"]],
];
