# Lumio design system

How Lumio looks and behaves, on the web and in the desktop app (which loads the same web app). The tokens live at the
top of [`apps/web/app/globals.css`](../apps/web/app/globals.css), with light values on `:root` and dark values on
`body.app-dark`. Components use tokens, never raw colours or sizes, so both themes stay in step.

## The look

Lumio is warm and friendly: tangerine, aubergine ink, and mint and lilac tints, with the egg mascot as the face of every
agent. Colour goes on large areas (the sidebar, greeting cards, the landing page); reading surfaces stay white, or deep
aubergine in dark mode.

- **The mascot** is in `public/agents/`. An agent without its own picture gets one from `defaultMascot(name)`
  (`components/mascots.ts`); Chief is always the waving one. It also greets on the empty chat, Daily Digest, sign-in,
  landing page and empty task and approval lists. Keep it out of dense lists beyond the avatar.
- **Fill and accent are two colours.** `--fill` (bright orange) goes behind `--on-fill` text on buttons, badges, switches and page
  icons. `--accent` is the deeper shade for text, links and lines. Orange text on white fails contrast, so never use
  `--fill` for text.
- **Contrast:** body and label text is at least 4.5:1 on the page and on the sidebar.

## Where it comes from

The principles are adapted from CRED's open-source **NeoPOP** design system
([neopop-web](https://github.com/CRED-CLUB/neopop-web), [neopop-android](https://github.com/CRED-CLUB/neopop-android)).
We take the ideas, not the brand: no CRED logo, typefaces, palette or loud colours. Lumio is an enterprise tool used
all day, so we turn NeoPOP's boldness down and keep its discipline.

| NeoPOP idea | What it means in NeoPOP | How Lumio uses it |
| --- | --- | --- |
| Depth from solid edges | Buttons are drawn with solid edge colours ("plunk"), not blurred shadows | Primary and secondary buttons carry a 2px solid bottom edge (`--accent-edge`, `--edge`). Pressing drops the face onto the edge |
| A few fixed button sizes | Big 50px, medium 40px, small 30px; primary and secondary; elevated and flat | Three control heights: 48 / 40 / 32px (`--control-lg/md/sm`), shared by buttons, fields, selects and pills |
| High contrast, few colours | Near-black and white surfaces; a small set of semantic colours (error, warning, info, success) | Neutral reading surfaces, one brand colour (orange), two supporting tints (mint, lilac), four semantic colours, each with a soft fill for badges |
| Type roles, not ad-hoc sizes | Named heading, body, caps and serif-heading styles | A fixed type scale (`--text-2xs` … `--text-4xl`), a rounded display face for titles, sentence case everywhere |
| Labelled inputs with a clear caret | Inputs have a caps label, placeholder at 30% opacity, blue caret, red error | Every field has a visible label or `aria-label`; placeholder uses `--faint`; focus is an accent border plus ring; `aria-invalid` turns the border red |
| Dark and light component sets | Each component has a dark and a light colour set | Every token has a dark value; a component never sets its own theme colours |
| Purposeful motion | Press animation on touch; shimmer for attention | Short, functional motion only: 140ms for state changes, 220ms for panels; no bounce; honours `prefers-reduced-motion` |

## Tokens

### Spacing
A 4px base: `--space-1` 4, `--space-2` 8, `--space-3` 12, `--space-4` 16, `--space-5` 20, `--space-6` 24,
`--space-8` 32, `--space-10` 40, `--space-12` 48. Gaps inside a control use 8; between controls 8–12; between
sections 24–32.

### Typography
- UI face: Figtree (`--font-ui`). Display face: Gabarito (`--font-display`) for page, hero and card titles.
- Scale: 11, 12, 13, 14, 15 (body), 17, 20, 24, 32, 44px (`--text-2xs` … `--text-4xl`).
- Weights: 400, 500, 600, 700. Buttons and labels 600; section labels 600–700 in sentence case at 13px. No all-caps labels and no
  small label above a title.
- Fields use 14px on desktop and 16px on phones, so iOS does not zoom when a field is focused.

### Colour
| Token | Use |
| --- | --- |
| `--bg` | Page background |
| `--surface` | Solid surfaces: dialogs, menus, fields, cards that must be opaque |
| `--panel` | Cards on the page (translucent glass in dark mode) |
| `--surface-sunken` | Disabled fields, recessed areas |
| `--lift` | Hover and selected rows |
| `--line`, `--line-strong` | Dividers and card borders |
| `--field`, `--field-border`, `--field-border-hover` | Inputs |
| `--text`, `--muted`, `--faint` | Primary, secondary and tertiary text |
| `--fill`, `--fill-hover`, `--on-fill` | The bright brand colour and the text on it: primary buttons, badges, switches, page icons |
| `--accent`, `--accent-hover`, `--accent-edge`, `--accent-soft`, `--on-accent` | The readable brand colour: links, text, focus, current step |
| `--sun-a`, `--sun-b`, `--sun-ink` | The Daily Digest greeting card and other warm gradients |
| `--tint-a`, `--tint-b`, `--tint-c` (+ `-ink`) | Large coloured cards: orange, mint, lilac. Always pair a tint with its own ink |
| `--user`, `--on-user` | The user's own chat bubble |
| `--danger`, `--ok`, `--warn` (+ `-text`, `-soft`) | Errors, success, waiting/attention; `-text` meets contrast on the page, `-soft` is the badge fill |
| `--scrim` | Behind dialogs |

### Shape and elevation
- Radius: `--radius-xs` 8 (small buttons, toasts), `--radius-control` 12 (buttons, fields), `--radius-sm` 16,
  `--radius` 22 (cards), `--radius-lg` 28 (dialogs), `--radius-pill` for pills and chips.
- Elevation: flat cards use a border only; `--elev-1` raised; `--elev-2` floating (menus, popovers, toasts);
  `--elev-3` dialogs. Buttons use the solid edge instead of a blur.

### Motion
`--motion-fast` 140ms, `--motion-standard` 220ms, easing `--ease-standard`. Buttons press down by the edge depth;
nothing scales or lifts on hover. All of it is turned off under `prefers-reduced-motion`.

## Pages

- Every page's name and icon are in `components/pages.tsx`. The sidebar, the Profile menu, the phone's top bar and the page
  title all read them there. Don't write a page name anywhere else.
- A page starts with `PageHead` (`components/PageHead.tsx`): icon, name, one or two lines on what it is for, and its actions on the
  right (below on phones). No label above the title, no hero card. The Daily Digest and an empty chat greet the user instead.
- Page width is `.page` everywhere, aligned left beside the sidebar.
- Section headings are `h2`: 17px in the interface face. The display face is for page, hero and card titles.
- `Tabs` (same file) switch views, and with `filter` they narrow one list. One look: a row of pills that scrolls sideways on
  phones, with a count only when it is above zero.

## Components

### Topics
- `components/Topic.tsx` gives each subject (to do, mail, schedule, bill, goal, approval…) one icon and one colour, used by the
  Daily Digest's sections and rows and by Needs you. Colours are `--tint-a/b/c` and the accent, so custom themes apply.
- `Empty` is a section with nothing in it (icon, one line, what to do); `Waiting` is its placeholder while it loads.

### Buttons
- `.btn` primary (`--fill` with edge), `.btn.secondary` (surface with neutral edge), `.btn.danger` (soft red),
  `.btn.small` 32px, default 40px, `.btn.large` 48px, `.btn.block` full width.
- One primary button per view or dialog. Destructive actions ask first, then show `.btn.danger`.
- Disabled buttons lose the edge and turn neutral; they never rely on opacity alone.
- `.icon-btn` is at least 32×32 and every icon-only button has an `aria-label`.
- `.pill` filters are 32px high; the selected one is dark ink (`--text` on `--bg`).

### Inputs
- One style for text, email, search, number, date, select and textarea: 40px high, 12px radius, `--field`
  background, `--field-border`, accent border plus ring on focus, sunken background when disabled.
- Selects use a drawn chevron so they match fields in both themes.
- Checkboxes and radios are 16px with `accent-color`; file inputs get a secondary-style button.
- Fields inside a composite control (the chat composer, the Daily Digest composer) are bare; the control shows focus.

### Dropdowns
- `SelectBox` is the same dropdown written with `<option>` children.
- Never a native `<select>`: iOS and macOS draw those as grey system menus whatever the theme. Use `Select` from
  `apps/web/app/components/Select.tsx`. It's themed, opens as a panel on desktop and a bottom sheet on phones, and
  supports the keyboard (arrows, Home/End, Enter, Escape, type a letter to jump).
- Choosing an agent always uses `AgentSelect`: agents in the sidebar's order, each with its own avatar and title.
  `allLabel` adds an "All agents" choice; `only` limits the list.
- `variant="bare"` inside composite controls (the Daily Digest composer), `field` everywhere else.

### Side panel
- An agent's **About** and **Routines** open in one panel on the right, from the ⓘ and clock buttons in the chat header
  (the clock in the top bar on phones), with tabs to switch between them. Escape or × closes it.
- On desktop it is a column of its own (`.shell.with-panel`, `--panel-w` 400px, 340px below 1180px wide): the chat
  narrows to fit and is never covered. On phones it is a full-screen sheet over the chat.
- About shows who the agent is, its skills, routines and Vault sign-ins, and every option the agent menu has. Its
  buttons ask AgentsNav to run the same actions as the menu (`AGENT_ACTION_EVENT` in `components/AgentAbout.tsx`).
- Right-clicking an agent on desktop opens its About panel. On phones the ⋯ button and a long press keep the menu.
- The panel is about the agent on screen: switching agent moves it along, and a group chat closes it.
- **Edit profile** and **Connectors** open inside the panel too (AgentsNav renders its form into `#side-panel-slot`), with
  a back arrow to About; Cancel, Save or Done return to About. Creating an agent or a group stays a dialog.

### Sidebar
- New chat, then six pages: Chat, Needs you, Daily Digest, Goals, Meetings and Automations (Workflows and Routines, which link
  to each other at the top of the page). Then the agents and past chats, and the Profile button at the foot.
- Phones have a tab bar at the bottom: Chat, Needs you, Digest and More, which opens the sidebar. It hides while typing.
- The button beside the bell collapses the sidebar to a 64px rail on desktop: the same pages, each agent's avatar
  (right-click for its About panel) and Profile. The choice is remembered on this device (`lumio.sidebar`). Phones keep
  the slide-in sidebar.

### Feedback
- Errors: `.err` text in `--danger-text`; notices: `.notice` on `--accent-soft`.
- Status chips (jobs, skills, flow nodes): running = accent, waiting = warn, done = ok, failed = danger, all on
  their soft fills.
- Toasts invert the theme (`--text` on `--bg`) so they read on any background.
- Empty states: dashed border, the mascot where there is room, one sentence and at most one primary action.

### Profile
Everything the workspace keeps for the user sits under **Profile**, not in the sidebar. The Profile button is
at the foot of the sidebar; its menu has two groups:
- **Your workspace:** Connectors (`/connectors`), What I know (`/memory`), Skills (`/skills`, see
  [SKILLS.md](SKILLS.md)), Artifacts (`/artifacts`),
  Saved runs (`/runs`), Vault (`/vault`).
- **Account:** Usage and cost (`/usage`), Your data (`/account`), then Sign out.

The menu header opens the **Profile** page (`/profile`): who is signed in and with which provider, five counts (people,
facts, artifacts, saved runs, vault sign-ins), a card for each workspace area and a compact row for the account
pages. Each area has its own icon tone (`--accent`, `--violet`, `--ok`); on this page the Vault is the one dark card.

- **Artifacts** lists what agents produced while following a skill (`GET /api/skills/artifacts`): links, files,
  and notes or IDs, filterable by kind, each with Copy and a link back to the chat or task it came from.
- **Vault** holds the sign-ins agents use on sites without a connector (`/api/browser/logins`). It used to be a
  section at the bottom of Saved runs. Passwords are encrypted before they are stored (`app.security.encrypt`), are
  never shown again and are left out of the data export. Each sign-in shows which agents may use it; only they can
  open its site (docs/BROWSING.md "Saved sign-ins"). A sign-in no agent may use shows "No agent can use it" in amber.

### Sign-in
- Uses the same tokens as the app and follows the saved theme (`lumio.theme`, dark when nothing is saved).
- Google and Microsoft are 48px secondary-style buttons.
- **Local demo account.** For local development only, `DEV_LOGIN=true` adds **Continue with local demo account**
  (`demo@lumio.local`, no password). The API refuses `POST /api/auth/dev/login` with 404 unless `DEV_LOGIN` is on
  **and** `PUBLIC_WEB_URL` is `localhost`, `127.0.0.1`, `::1` or a `*.localhost` name. We do not ship a default
  username and password: in a commercial, multi-user product, a known login on a deployed server is an open door
  to every workspace. Tested in `apps/api/tests/test_dev_login.py`.

## Audit (November 2026)

Every screen in `apps/web/app` checked in light and dark, at 1440px and 390px wide.

| Area | Finding | Fix |
| --- | --- | --- |
| All fields, dark mode | Inputs kept a white background while dark mode made their text near-white, so typed text was barely visible (Account, Saved runs, Connectors search) | Fields use `--field` and `--field-border`, defined for both themes |
| Sidebar, `AgentsNav` | Agent rows stretched to fill the panel (a 150px-tall Chief card) because the list grid stretched its rows | `align-content: start` |
| Scheduled work | Filter pills stretched into tall ovals; the agent select and search stacked | Toolbar centred; pills 32px; filters on one row (wrapping on phones) |
| Selects | Native look, different heights from fields, white in dark mode | Shared field style with a drawn chevron |
| Buttons | Primary lifted on hover; danger pink was unreadable when disabled in dark mode; send button was black in light and blue in dark | One button system with edge and press; neutral disabled state; send uses the accent in both themes |
| Sign-in | Own purple accent and hard-coded colours; always light | Rebuilt on tokens; follows the theme; local demo button |
| Job timeline, skill chips, flow nodes | Hard-coded greens, reds and blues that clashed in dark mode | Semantic tokens with soft fills |
| Menus, toasts, dialogs | Mixed shadows; toast dark-on-dark in dark mode; translucent dialog scrim colours | `--elev-2` for menus, inverted toast, `--scrim`, dialogs scroll inside the viewport |
| Chat composer (phone) | Placeholder wrapped and was cut off | Shorter placeholders |
| Composite fields | A focus ring appeared inside the chat and Daily Digest composers | The composer shows focus with the accent border instead |
| Pages | Pages stretched to any width | `.page` capped at `--page-max` (1200px) |

Still open: page titles mix the serif (most pages) and sans (sign-in form, dialogs) on purpose: serif for page
titles, sans inside forms. Older one-off components still use some raw values; move them to tokens when you touch
them.

## Connectors

`/connectors` is a directory (28 Dec 2026): search, then Available and Connected. Available shows three featured apps, the
user's own systems (MCP server, GitHub, messaging channels, deploy keys), then the catalog grouped by each app's own
category, five rows each with See all. Groups, order and featured apps come from the catalog's category and popularity
order; no app or category is named in the code. Connect on a row starts the sign-in; apps that need a key, and every View,
open the app's page (who may use it, reconnect, remove), which is a step in the browser history so Back returns to the
list. Apps whose sign-in expired are listed first under Connected. On phones the featured cards swipe sideways.
