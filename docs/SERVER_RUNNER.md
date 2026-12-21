# Server runner: your own computer for scheduled jobs

Scheduled routines and event automations run unattended. Without a server runner their computer is the E2B
cloud computer, so when E2B is down those runs fail, and every minute is billed by E2B. With a server runner they
run on an always-on VM you own, and E2B is used only when a job really needs it.

## Where a job's computer runs

| Job | Computer |
|---|---|
| Chat on the website | E2B cloud computer, or your own Mac/PC while the desktop app is online (docs/SANDBOX.md) |
| Chat in the desktop app | Your own computer |
| **Scheduled routine / event automation** | **Your server**, when `SERVER_RUNNER_URL` is set |
| A job started from the desktop app | That computer, as before |

A job on the server keeps everything in one place: terminal, Python, files and a headless Chromium browser
(logging in, filling forms, downloads). It moves to E2B **for the rest of its run** only when:

1. a step needs a real desktop: `computer_act`, `computer_control`, or handing control to the user;
2. a site blocks the headless browser (bot wall or CAPTCHA); the step is retried on E2B's real desktop browser;
3. the server is down, full, or stops answering.

On a move, the job's files on the server are packed and unpacked at the same paths on E2B (up to 50 MB; caches
and `node_modules` are skipped). Browser sign-ins carry over through the saved browser profile, as between any
two computers. The agent is told about the move in the tool result (`computer_note`), and the job's history gets
one line: "Ran on your server (N computer steps)" or "Started on your server, then moved to the cloud computer: why".

The website and the user see no difference: routines are set up and their runs are shown exactly as before.

## How it works

```
Render (API + job worker)                         Your VM
  scheduled job fires                               lumio-runner (systemd, 127.0.0.1:8790)
  agent calls a computer tool  -- HTTPS+token -->    Caddy (TLS) -> runner -> docker
  connectors/server_box.py                           one container per user ("box"):
    looks like a Daytona sandbox                       /home/daytona on a per-user volume
    to connectors/daytona_box.py                       Python, Node, git, Playwright Chromium
```

- `apps/runner/runner.py`: standard-library HTTP service with `exec`, `read`, `write`, `list`, `ensure`,
  `stop`, `delete`, and `/health`. Bearer token checked in constant time.
- `apps/runner/box.Dockerfile`: the box image (Playwright's Ubuntu image plus common Python and Node tools).
- `app/connectors/server_box.py`: the API side. `begin_job()` places scheduled and event jobs on the server.
  `ServerComputer` gives `process.exec` and `fs.*` with Daytona's signatures, so every existing computer tool and
  the browser daemon (`computer_daemon.py`, headless outside E2B Desktop) work unchanged.
- `app/connectors/daytona_box.py`: `call_daytona` decides server or cloud for each call and does the moves.

## Isolation

- One container and one volume per user. The box key is a hash, so the VM never sees user ids.
- Containers can't talk to each other (`enable_icc=false`) or reach the cloud metadata address.
- Boxes run as a non-root user with all capabilities dropped, `no-new-privileges`, and memory, CPU, process and
  shared-memory limits. `tini` is PID 1.
- `--gvisor` on install runs boxes under gVisor for a stronger kernel boundary.
- The runner token lives only in `/etc/lumio-runner.env` and on the API. It never enters a box.
- Boxes stop after 20 idle minutes; files stay on the volume. Deleting a Lumio account deletes the user's box
  and volume.

## Setup

1. Create a VM: **Ubuntu 24.04, 4 vCPU, 16 GB RAM, 80 GB disk** (for example Hetzner CX42). That's enough
   for about 4–6 jobs with browsers at once; raise `RUNNER_MAX_BOXES` with more memory (about 2.5 GB per box).
2. Point a DNS name at it (for example `runner.yourdomain.com`).
3. On the VM:
   ```bash
   git clone https://github.com/specialshweta26/Checkme.git && cd Checkme/apps/runner
   sudo bash install.sh --domain runner.yourdomain.com
   ```
   Add `--gvisor` for gVisor. The script installs Docker, builds the box image, starts the runner under systemd,
   sets up HTTPS with Caddy, and opens only SSH, 80 and 443.
4. On the Lumio API service (Render, Environment), set:
   - `SERVER_RUNNER_URL=https://runner.yourdomain.com`
   - `SERVER_RUNNER_TOKEN=` the `RUNNER_TOKEN` value from `/etc/lumio-runner.env` on the VM.

   Then redeploy. `SERVER_RUNNER_JOBS=false` turns it off without removing the settings.

## Operating

- Status: `systemctl status lumio-runner`, logs: `journalctl -u lumio-runner -f`.
- Running boxes: `docker ps --filter label=app=lumio-box`.
- Update the runner or image: `git pull` and re-run `install.sh` (the token is kept).
- If the server is down, jobs keep working on E2B. The API checks `/health` every 30 seconds and skips the
  server while it's down or full.

## Limits

- No visible desktop on the server: GUI apps and user takeover always use E2B.
- The website's live-screen panel shows the cloud computer, not a job running on the server. The job's steps
  and results show as usual.
