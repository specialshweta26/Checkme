# Lumio desktop (Mac and Windows)

Wraps the Lumio website in a Tauri 2 window and runs a sidecar on this machine.

- **Website:** always the cloud computer (E2B).
- **This app:** files inside user-granted folders, Lumio's own Chrome profile, live screen, and teaching on this computer. Terminal and Python run directly, with no prompt. To be asked first, set `LUMIO_ASK_BEFORE_RUN=1` or create an `ask-before-running` file in Lumio's data folder; then each run asks in a native prompt, except read-only data analysis (`src-tauri/src/analysis.py`). Shell and files never move to E2B from this app: if the sidecar is offline the agent is told the app isn't connected. Terminal and Python run inside the user's sandbox when it is on (macOS `sandbox-exec`, or Docker): writes only in granted folders, no access to keys or Lumio's own data, filtered environment. See [docs/SANDBOX.md](../../docs/SANDBOX.md). Background jobs started here stay on this computer too. Browser, boot, and teaching never open E2B from this app.

The sidecar polls `/api/desktop/jobs` (outbound), so it works behind NAT. Sign in inside the window; pairing is automatic.

## Run locally

Needs [Rust](https://rustup.rs/) and the Tauri [prerequisites](https://v2.tauri.app/start/prerequisites/) (Xcode CLT on Mac; WebView2 on Windows).

```bash
# API + web already running (docker compose up, or local Next on :3000)
cd apps/desktop
npm install
npm run dev
```

`LUMIO_URL` defaults to `http://localhost:3000` in debug. Point at production:

```bash
LUMIO_URL=https://checkme-web-kw68.onrender.com npm run dev
```

## Build installers

Same codebase. Build on the OS you want the installer for (Tauri does not cross-compile this app from Mac to Windows).

```bash
# On this Mac → .dmg
# On Windows (WebView2 + Rust) → NSIS .exe
LUMIO_URL=https://checkme-web-kw68.onrender.com npm run build
```

Artifacts land in `src-tauri/target/release/bundle/`. File tools stay inside granted folders. Terminal uses `bash` on Mac and `cmd.exe` on Windows, and only after the user allows that command in the prompt.

macOS Gatekeeper treats a browser-downloaded unsigned app as damaged. Install with `curl -fsSL <site>/install-mac.sh | bash`, or after copying to Applications run `xattr -cr /Applications/Lumio.app`.

## Updates

Release builds check GitHub's latest release at startup and every 6 hours, and offer **Update now**. The app verifies each
update against the public key in `tauri.conf.json` before installing it, and the release workflow signs with the
`TAURI_SIGNING_PRIVATE_KEY` and `TAURI_SIGNING_PRIVATE_KEY_PASSWORD` secrets. If the private key is lost, installed apps
can't accept new updates and everyone has to reinstall by hand. To release, push a tag like `desktop-v0.1.12`: the app's
version comes from the tag.

## Mac signing

macOS keeps permissions such as Screen Recording by an app's signature. Mac releases are signed with one self-signed
certificate from the `MAC_SIGNING_P12` and `MAC_SIGNING_PASSWORD` secrets, so updates keep those permissions. Without
those secrets, builds are ad-hoc signed and every update loses them. `scripts/create-signing-cert.sh` creates the
certificate once. Keep the `.p12` backed up: replacing it costs users their permissions one more time.

## Folder grants

There is no automatic home-folder or `~/Lumio` jail. The user grants folders with the native picker (**This computer** in the app, or the agent calls `grant_folder`). List, search, read, write, copy, move, and delete run only inside those folders. Writing, copying or moving into a folder that doesn't exist yet creates it, but only inside a granted folder. Terminal and Python ask before each run (`src-tauri/src/approval.rs`): **Run**, **Don't run**, or on Mac **Allow until Lumio quits** (kept in memory only). No answer in 120 seconds is a no. The Lumio browser uses a separate profile under the app data directory; it does not read Chrome/Edge/Safari profiles.
