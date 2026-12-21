# Lumio server runner

An always-on computer for Lumio's scheduled routines and event automations, on a VM you own. Each user gets
their own locked-down Docker container with a terminal, files, Python and a headless browser. Jobs move to the E2B
cloud computer only when they need a real desktop, a site blocks the headless browser, or this server is down.

- `install.sh`: one-command install on Ubuntu 24.04 (`sudo bash install.sh --domain runner.example.com`)
- `runner.py`: the runner service (standard library only)
- `box.Dockerfile`: the per-user container image
- `lumio-runner.service`: the systemd unit

Full design, setup and operations: [docs/SERVER_RUNNER.md](../../docs/SERVER_RUNNER.md).
