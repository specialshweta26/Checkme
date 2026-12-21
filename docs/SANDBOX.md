# Sandbox and "use my computer"

Two per-user settings, on **Profile → Sandbox and your computer** (`/sandbox`), stored in `users.computer_prefs`
(`apps/api/app/desktop/prefs.py`).

## Use my computer

While the Lumio desktop app is online, a chat on the website runs on the user's own computer instead of their cloud
computer (E2B). This saves cloud-computer time and lets the agent use the user's own files and tools.

A website turn uses the computer only when all of these hold, checked once when the turn starts
(`prefs.use_my_computer`):

- the setting is on (the default);
- the desktop app is paired, enabled, not set to prefer the cloud, and online now;
- the app can sandbox commands (it reports the `sandbox` feature), or the user turned the sandbox off.

The turn then runs as a desktop turn (`client_kind = desktop`, with `on_my_computer_from_web()` true): shell, files,
browser and the live screen use the computer, as in the desktop app. If the app goes offline mid-turn, tools say so;
they don't switch to the cloud computer, where the user's files don't exist. Background jobs the turn starts record
`client = web` and run on the cloud computer, because a laptop can close before they finish. The live-screen and file
endpoints on the website follow the same rule (`desktop.agent.wants_local_computer`).

## The sandbox

Every `exec` and `run_code` job sent to the desktop app carries the user's policy (`sandbox` in the job's arguments).
The app enforces it (`apps/desktop/src-tauri/src/sandbox.rs`). Older apps ignore it and run commands as before, so
website chats never move to an older app while the sandbox is on.

| Setting | Default | Notes |
| --- | --- | --- |
| Enabled / backend | on, `auto` | `auto`: the built-in sandbox on a Mac; Docker elsewhere when it's running; otherwise unsandboxed as before, and the app doesn't report `sandbox`, so website chats stay on the cloud computer. An explicit `os` or `docker` that this computer can't provide refuses the command with `need: sandbox`. `os`: macOS only. `docker`: Docker must be running. `none`: run as before. |
| Network | on | Off: no network except local Unix sockets (`seatbelt`), `--network none` (Docker). |
| CPU time | none | `ulimit -t` seconds, Mac and Docker. |
| Memory, CPU cores | none | Docker only (`--memory`, `--cpus`). macOS can't cap a process's memory. |
| Image | `python:3.12-slim` | Docker only. |
| Environment | `PATH HOME TERM LANG LC_ALL LC_CTYPE USER SHELL TMPDIR` | Only these reach the command. Names that look like secrets (`*KEY*`, `*TOKEN*`, `*SECRET*`, `*PASSWORD*`, `AWS_*`, `GITHUB_*`, `LD_*`, `DYLD_*`, …) are refused by both the server and the app. |

### macOS (`seatbelt`)

The command runs under `/usr/bin/sandbox-exec` with a generated profile:

- **Writes** only to the working folder, granted folders, temp (`/private/tmp`, `/private/var/folders`, `$TMPDIR`),
  package caches (`~/.cache`, `~/.npm`, `~/.yarn`, `~/.pnpm-store`, `~/Library/Caches`, `~/Library/pnpm`) and terminal
  devices.
- **No reading or writing** SSH, cloud and package-registry credentials (`~/.ssh`, `~/.aws`, `~/.gnupg`, `~/.azure`,
  `~/.kube`, `~/.docker`, `~/.config/gcloud`, `~/.config/gh`, `~/.netrc`, `~/.git-credentials`, `~/.npmrc`,
  `~/.pypirc`), keychains, cookies, mail, messages, browser profiles, 1Password, the privacy database, and Lumio's own
  data folder (its browser profile and sign-in). This holds even when the user granted the whole home folder. The only
  exceptions are the script files the app wrote for this run, and folders the user granted inside Lumio's data folder.
- Reading anything else is allowed, so system tools, compilers and project files work.

`bash -l` still runs the user's login profile (for `PATH`), so a variable exported there is visible to the command.

### Docker

A throwaway container (`docker run --rm`) with the working folder and granted folders mounted at the same paths
(`/host/c/...` on Windows), the script files mounted read-only, `--pids-limit 512`, `--security-opt no-new-privileges`,
the network, memory and CPU limits above, and the listed environment variables.

### Windows

No built-in sandbox yet: `auto` uses Docker when it's running, and otherwise runs commands as before (desktop chats
keep working; website chats stay on the cloud computer). Choose **Docker** to require isolation.

## What the agent is told

`deep.shell_routing_hint` says where it is working ("on the Lumio website … through their desktop app" or "in the
Lumio desktop app"), and that a result blocked by the sandbox (`sandbox_note`) must be reported, not worked around.

## Tests

- `apps/api/tests/test_computer_prefs.py`: cleaning, policy attached to shell and Python jobs only, when a website turn
  uses the computer, background jobs stay in the cloud, the prompt, and per-user storage.
- `apps/desktop/src-tauri/src/sandbox.rs` (Mac): writes outside the working folder fail, keys and Lumio's data can't be
  read even with the home folder granted, secret variables aren't passed, network off blocks `curl`.
- `src/lib.rs` `sandboxed_python_and_shell_work_in_the_granted_folder_only`: Python through the real runner.
