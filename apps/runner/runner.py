#!/usr/bin/env python3
"""Lumio server runner: the always-on computer for scheduled and event jobs (docs/SERVER_RUNNER.md).

Each Lumio user gets their own Docker container ("box") with a persistent home volume at /home/daytona, the same
layout the API already uses for its cloud computers. The API drives a box through four calls: exec, read, write
and list. The browser daemon runs inside the box (headless Chromium) and is reached through exec, as on Daytona.

Isolation:
- one container and one volume per user; containers can't reach each other (icc off) or the cloud metadata address;
- non-root user, all capabilities dropped, no-new-privileges, memory, CPU and process limits, tini as PID 1;
- optional gVisor (RUNNER_RUNTIME=runsc);
- the runner token never enters a box.

Standard library only. Configured by environment (see install.sh / lumio-runner.env).
"""

from __future__ import annotations

import base64
import hmac
import json
import logging
import os
import re
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

VERSION = "1"
TOKEN = os.environ.get("RUNNER_TOKEN", "")
BIND = os.environ.get("RUNNER_BIND", "127.0.0.1")
PORT = int(os.environ.get("RUNNER_PORT", "8790"))
IMAGE = os.environ.get("RUNNER_IMAGE", "lumio-box:latest")
NETWORK = os.environ.get("RUNNER_NETWORK", "lumio-boxes")
RUNTIME = os.environ.get("RUNNER_RUNTIME", "")  # "runsc" for gVisor
MEMORY = os.environ.get("RUNNER_BOX_MEMORY", "3g")
CPUS = os.environ.get("RUNNER_BOX_CPUS", "2")
PIDS = os.environ.get("RUNNER_BOX_PIDS", "1024")
SHM = os.environ.get("RUNNER_BOX_SHM", "1g")
MAX_BOXES = int(os.environ.get("RUNNER_MAX_BOXES", "6"))
IDLE_MIN = float(os.environ.get("RUNNER_IDLE_MINUTES", "20"))
MAX_BODY = int(os.environ.get("RUNNER_MAX_BODY_MB", "60")) * 1024 * 1024
MAX_OUT = 2_000_000
HOME = "/home/daytona"
USER = "daytona"

BOX_KEY = re.compile(r"^[a-f0-9]{16,64}$")
ENV_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")

log = logging.getLogger("lumio-runner")
_last_used: dict[str, float] = {}
_box_locks: dict[str, threading.Lock] = {}
_state_lock = threading.Lock()


class RunnerError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


def container(key: str) -> str:
    return f"lumio-box-{key}"


def volume(key: str) -> str:
    return f"lumio-home-{key}"


def docker(*args: str, data: bytes | None = None, timeout: float = 60) -> subprocess.CompletedProcess:
    return subprocess.run(["docker", *args], input=data, capture_output=True, timeout=timeout)


def running_boxes() -> list[str]:
    out = docker("ps", "--filter", "name=^lumio-box-", "--format", "{{.Names}}", timeout=20)
    return [n.strip()[len("lumio-box-"):] for n in out.stdout.decode().splitlines() if n.strip()]


def box_state(key: str) -> str:
    out = docker("inspect", "-f", "{{.State.Status}}", container(key), timeout=20)
    return out.stdout.decode().strip() if out.returncode == 0 else ""


def box_outdated(key: str) -> bool:
    """The box was made from an older image (install.sh rebuilt it): recreate it; the home volume stays."""
    have = docker("inspect", "-f", "{{.Image}}", container(key), timeout=20)
    want = docker("image", "inspect", "-f", "{{.Id}}", IMAGE, timeout=20)
    if have.returncode != 0 or want.returncode != 0:
        return False
    return have.stdout.decode().strip() != want.stdout.decode().strip()


def run_args(key: str) -> list[str]:
    args = [
        "run", "-d", "--init",
        "--name", container(key),
        "--hostname", "lumio",
        "--label", "app=lumio-box",
        "--network", NETWORK,
        "--user", USER,
        "--workdir", HOME,
        "--memory", MEMORY, "--memory-swap", MEMORY,
        "--cpus", CPUS,
        "--pids-limit", PIDS,
        "--shm-size", SHM,
        "--cap-drop", "ALL",
        "--security-opt", "no-new-privileges",
        "-v", f"{volume(key)}:{HOME}",
    ]
    if RUNTIME:
        args += ["--runtime", RUNTIME]
    return args + [IMAGE, "sleep", "infinity"]


def _lock(key: str) -> threading.Lock:
    with _state_lock:
        return _box_locks.setdefault(key, threading.Lock())


def ensure_box(key: str) -> None:
    """Start this user's box (creating it on first use). Refuses with 503 when the server is full."""
    with _lock(key):
        state = box_state(key)
        if state and box_outdated(key):
            docker("rm", "-f", container(key), timeout=60)
            state = ""
        if state == "running":
            _last_used[key] = time.time()
            return
        if len(running_boxes()) >= MAX_BOXES:
            raise RunnerError(503, "busy: the server is running its maximum number of computers")
        if state:
            out = docker("start", container(key), timeout=60)
        else:
            out = docker(*run_args(key), timeout=120)
        if out.returncode != 0:
            raise RunnerError(500, "could not start the computer: " + out.stderr.decode()[-400:])
        _last_used[key] = time.time()


def clean_env(env: dict | None) -> list[str]:
    args: list[str] = []
    for k, v in (env or {}).items():
        if ENV_NAME.match(str(k)):
            args += ["-e", f"{k}={v}"]
    return args


def box_path(path: str) -> str:
    path = str(path or "")
    if not path.startswith("/") or "\x00" in path:
        raise RunnerError(400, "path must be absolute")
    return path


def exec_in(key: str, command: str, cwd: str | None, env: dict | None, timeout: int) -> dict:
    ensure_box(key)
    secs = max(1, min(int(timeout or 60), 3600))
    cwd = box_path(cwd or HOME)
    args = ["exec", "-u", USER, "-w", cwd, *clean_env(env), container(key), "timeout", "-k", "5", str(secs), "bash", "-lc", command]
    try:
        out = docker(*args, timeout=secs + 30)
    except subprocess.TimeoutExpired:
        return {"exit_code": 124, "result": f"command timed out after {secs}s"}
    finally:
        _last_used[key] = time.time()
    text = out.stdout.decode(errors="replace")
    err = out.stderr.decode(errors="replace")
    if err.strip():
        text = (text + ("\n" if text and not text.endswith("\n") else "") + err) if text else err
    if len(text) > MAX_OUT:
        text = text[:MAX_OUT] + "\n[output truncated]"
    return {"exit_code": out.returncode, "result": text}


def read_file(key: str, path: str) -> bytes:
    ensure_box(key)
    out = docker("exec", "-u", USER, container(key), "cat", "--", box_path(path), timeout=120)
    _last_used[key] = time.time()
    if out.returncode != 0:
        raise RunnerError(404, out.stderr.decode(errors="replace")[-300:] or "file not found")
    return out.stdout


def write_file(key: str, path: str, data: bytes) -> None:
    ensure_box(key)
    path = box_path(path)
    script = 'mkdir -p -- "$(dirname -- "$1")" && cat > "$1"'
    out = docker("exec", "-i", "-u", USER, container(key), "sh", "-c", script, "sh", path, data=data, timeout=120)
    _last_used[key] = time.time()
    if out.returncode != 0:
        raise RunnerError(400, out.stderr.decode(errors="replace")[-300:] or "could not write the file")


LIST_PY = (
    "import json,os,sys\n"
    "p=sys.argv[1]\n"
    "print(json.dumps([{'name':e.name,'is_dir':e.is_dir(follow_symlinks=False)} for e in os.scandir(p)]))\n"
)


def list_dir(key: str, path: str) -> list[dict]:
    ensure_box(key)
    out = docker("exec", "-u", USER, container(key), "python3", "-c", LIST_PY, box_path(path), timeout=60)
    _last_used[key] = time.time()
    if out.returncode != 0:
        raise RunnerError(404, out.stderr.decode(errors="replace")[-300:] or "folder not found")
    return json.loads(out.stdout.decode() or "[]")


def stop_box(key: str) -> None:
    with _lock(key):
        docker("stop", "-t", "5", container(key), timeout=60)
        _last_used.pop(key, None)


def delete_box(key: str) -> None:
    """Remove the user's computer and its files (account deletion)."""
    with _lock(key):
        docker("rm", "-f", container(key), timeout=60)
        docker("volume", "rm", "-f", volume(key), timeout=60)
        _last_used.pop(key, None)


def reap_idle() -> None:
    while True:
        time.sleep(60)
        try:
            cutoff = time.time() - IDLE_MIN * 60
            for key in running_boxes():
                if _last_used.get(key, 0) < cutoff:
                    log.info("stopping idle box %s", key[:8])
                    stop_box(key)
        except Exception:  # noqa: BLE001
            log.exception("idle reaper failed")


def authorized(header: str) -> bool:
    if not TOKEN:
        return False
    given = header[7:] if header.startswith("Bearer ") else ""
    return hmac.compare_digest(given.encode(), TOKEN.encode())


def handle(path: str, body: dict) -> dict:
    if path == "/health":
        return {"ok": True, "version": VERSION, "running": len(running_boxes()), "max": MAX_BOXES}
    key = str(body.get("box") or "")
    if not BOX_KEY.match(key):
        raise RunnerError(400, "bad box key")
    if path == "/v1/exec":
        return exec_in(key, str(body.get("command") or ""), body.get("cwd"), body.get("env"), int(body.get("timeout") or 60))
    if path == "/v1/read":
        return {"data": base64.b64encode(read_file(key, str(body.get("path") or ""))).decode()}
    if path == "/v1/write":
        write_file(key, str(body.get("path") or ""), base64.b64decode(str(body.get("data") or "")))
        return {"ok": True}
    if path == "/v1/list":
        return {"entries": list_dir(key, str(body.get("path") or ""))}
    if path == "/v1/ensure":
        ensure_box(key)
        return {"ok": True, "state": "running"}
    if path == "/v1/stop":
        stop_box(key)
        return {"ok": True}
    if path == "/v1/delete":
        delete_box(key)
        return {"ok": True}
    raise RunnerError(404, "unknown call")


class Handler(BaseHTTPRequestHandler):
    server_version = "lumio-runner/" + VERSION

    def log_message(self, fmt, *args):  # noqa: N802 - keep request bodies out of logs
        log.info("%s %s", self.command, self.path.split("?")[0])

    def _send(self, status: int, payload: dict) -> None:
        raw = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):  # noqa: N802
        if self.path != "/health":
            return self._send(404, {"error": "not found"})
        if not authorized(self.headers.get("Authorization", "")):
            return self._send(401, {"error": "unauthorized"})
        try:
            return self._send(200, handle("/health", {}))
        except Exception as exc:  # noqa: BLE001
            return self._send(500, {"error": str(exc)[:300]})

    def do_POST(self):  # noqa: N802
        if not authorized(self.headers.get("Authorization", "")):
            return self._send(401, {"error": "unauthorized"})
        size = int(self.headers.get("Content-Length") or 0)
        if size > MAX_BODY:
            return self._send(413, {"error": "too large"})
        try:
            body = json.loads(self.rfile.read(size) or b"{}")
            return self._send(200, handle(self.path, body))
        except RunnerError as exc:
            return self._send(exc.status, {"error": str(exc)})
        except Exception as exc:  # noqa: BLE001
            log.exception("call failed")
            return self._send(500, {"error": type(exc).__name__ + ": " + str(exc)[:300]})


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    if len(TOKEN) < 32:
        raise SystemExit("RUNNER_TOKEN must be set (32+ characters)")
    threading.Thread(target=reap_idle, daemon=True).start()
    server = ThreadingHTTPServer((BIND, PORT), Handler)
    log.info("lumio runner %s on %s:%s (max %s boxes)", VERSION, BIND, PORT, MAX_BOXES)
    server.serve_forever()


if __name__ == "__main__":
    main()
