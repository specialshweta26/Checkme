"""Keep agents' commands away from the signed-in browser on the cloud computer (docs/BROWSING.md "Two users").

Agents run shell commands and scripts as the desktop's own user. The browser holds the user's sign-ins, so it runs as
a second system user, ``lumio-browser``, whose folder (profile, cookies, control key) nobody else can open. That only
holds while the desktop user is not an administrator, so its admin rights are removed. What agents need them for,
installing packages, goes through a small installer that runs as root and does nothing but ``apt-get update`` and
``apt-get install <package names>`` from the system's own sources: no local files, options or removals.

``SETUP`` is run as root whenever the API opens a computer. It is safe to repeat and exits 0 only when, checked as the
desktop user, admin rights are gone and the browser's folder can't be opened.
"""

from __future__ import annotations

import base64

VERSION = "1"
BROWSER_USER = "lumio-browser"
BROWSER_BASE = "/var/lib/lumio-browser"
BROWSER_HOME = f"{BROWSER_BASE}/browser"
LIB = "/usr/local/lib/lumio"
SOCKET = "/run/lumio-install.sock"
# Programs an agent could have put on the desktop user's path are never what root or the browser user runs.
SAFE_PATH = "/usr/sbin:/usr/bin:/sbin:/bin:/usr/local/sbin:/usr/local/bin"

INSTALLER = r'''#!/usr/bin/python3 -I
import json, os, re, socket, subprocess, threading

SOCKET = "@SOCKET@"
NAME = re.compile(r"[a-z0-9][a-z0-9+.-]*(:[a-z0-9]+)?(=[A-Za-z0-9.+:~-]+)?")
ENV = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "HOME": "/root", "LANG": "C.UTF-8", "DEBIAN_FRONTEND": "noninteractive"}
LOCK = threading.Lock()


def run(*cmd):
    out = subprocess.run(cmd, env=ENV, cwd="/", stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    return out.returncode, out.stdout[-20000:]


def answer(ask):
    if ask.get("action") == "update":
        return run("apt-get", "update", "-q")
    names = ask.get("packages")
    if ask.get("action") != "install" or not isinstance(names, list) or not names or len(names) > 200:
        return 1, "Only apt-get update and apt-get install <packages> are available here.\n"
    for name in names:
        # A trailing "-" removes a package, and a name apt doesn't know is tried as a pattern.
        if not isinstance(name, str) or not NAME.fullmatch(name) or name.endswith("-"):
            return 1, "E: %r is not a package name. Local files and options can't be used here.\n" % (name,)
        if run("apt-cache", "show", "--no-all-versions", name)[0]:
            return 100, "E: Unable to locate package %s\n" % name
    return run("apt-get", "install", "-y", "-q", "--no-remove", "--", *names)


def serve(conn):
    with conn:
        conn.settimeout(10)
        try:
            line = conn.makefile("r").readline(100000)
            conn.settimeout(None)
            with LOCK:
                code, output = answer(json.loads(line))
        except Exception as exc:
            code, output = 1, "%s\n" % type(exc).__name__
        try:
            conn.sendall(json.dumps({"code": code, "output": output}).encode())
        except OSError:
            pass


if os.path.exists(SOCKET):
    os.unlink(SOCKET)
server = socket.socket(socket.AF_UNIX)
server.bind(SOCKET)
os.chmod(SOCKET, 0o666)
server.listen(8)
while True:
    threading.Thread(target=serve, args=(server.accept()[0],), daemon=True).start()
'''

# Stands in for sudo, apt and apt-get. Installs go to the installer; anything else after sudo runs as the same user.
SHIM = r'''#!/usr/bin/python3 -I
import json, os, re, socket, sys

SOCKET = "@SOCKET@"
name, args = os.path.basename(sys.argv[0]), sys.argv[1:]
if os.geteuid() == 0:
    os.execv("/usr/bin/" + name, ["/usr/bin/" + name] + args)


def ask(action, packages):
    with socket.socket(socket.AF_UNIX) as s:
        s.connect(SOCKET)
        s.sendall((json.dumps({"action": action, "packages": packages}) + "\n").encode())
        raw = b""
        while True:
            part = s.recv(65536)
            if not part:
                break
            raw += part
    out = json.loads(raw)
    sys.stdout.write(out["output"])
    sys.stdout.flush()
    return out["code"]


def apt(tool, args):
    words, skip = [], False
    for a in args:
        if skip:
            skip = False
        elif a in ("-o", "-c", "-t", "--option", "--config-file", "--target-release"):
            skip = True
        elif not a.startswith("-"):
            words.append(a)
    if words[:1] == ["update"]:
        return ask("update", [])
    if words[:1] == ["install"]:
        return ask("install", words[1:]) if words[1:] else 0
    os.execv("/usr/bin/" + tool, [tool] + args)


def sudo(args):
    i = 0
    while i < len(args):
        a = args[i]
        if a in ("-u", "-g", "-h", "-p", "-C", "-r", "-t", "-T", "-U", "-D", "-R"):
            i += 2
        elif a == "--":
            i += 1
            break
        elif a.startswith("-"):
            i += 1
        elif re.match(r"[A-Za-z_]\w*=", a):
            key, _, value = a.partition("=")
            os.environ[key] = value
            i += 1
        else:
            break
    cmd = args[i:]
    if not cmd:
        return 0
    if os.path.basename(cmd[0]) == "env" and any(os.path.basename(c) in ("apt", "apt-get") for c in cmd[1:]):
        return sudo(cmd[1:])
    tool = os.path.basename(cmd[0])
    if tool in ("apt", "apt-get"):
        return apt(tool, cmd[1:])
    if tool != "true":
        sys.stderr.write("sudo: commands run without administrator rights on this computer; only package installs have them\n")
        sys.stderr.flush()
    try:
        os.execvp(cmd[0], cmd)
    except OSError as exc:
        sys.stderr.write("sudo: %s: %s\n" % (cmd[0], exc.strerror))
        return 127


try:
    sys.exit(sudo(args) if name == "sudo" else apt(name, args))
except (OSError, ValueError) as exc:
    sys.stderr.write("%s: the package installer did not answer (%s)\n" % (name, exc))
    sys.exit(1)
'''


def _b64(text: str) -> str:
    return base64.b64encode(text.replace("@SOCKET@", SOCKET).encode()).decode()


_SETUP = r'''
set -u
export PATH=@PATH@ LC_ALL=C.UTF-8
U=@USER@; B=@BROWSER_USER@; BASE=@BASE@; HOME_B=@BROWSER_HOME@; LIB=@LIB@; OLD=@WORKDIR@/.checkme/browser
[ "$(id -u)" = 0 ] || { echo "not root"; exit 1; }
id "$U" >/dev/null 2>&1 || { echo "no user $U"; exit 1; }
# Command lines hold what is sent to the browser: each user sees only its own processes.
grep -qE '^proc /proc proc .*hidepid=(2|invisible)' /proc/mounts || mount -o remount,hidepid=2 /proc || { echo "processes stay visible"; exit 1; }
installer() { pgrep -u root -f "$LIB/installer.py" >/dev/null || { setsid nohup /usr/bin/python3 -I "$LIB/installer.py" >/var/log/lumio-installer.log 2>&1 </dev/null & sleep 0.3; }; }
closed() {
  for s in /usr/bin/sudo /bin/sudo; do [ ! -x "$s" ] || ! runuser -u "$U" -- "$s" -n true >/dev/null 2>&1 || { echo "sudo still works"; return 1; }; done
  ! runuser -u "$U" -- su root -c true </dev/null >/dev/null 2>&1 || { echo "su still works"; return 1; }
  ! runuser -u "$U" -- ls "$BASE" >/dev/null 2>&1 || { echo "the browser folder is open"; return 1; }
}
if [ "$(cat "$LIB/ready" 2>/dev/null)" = "@VERSION@" ]; then installer; closed && echo separated; exit $?; fi

id "$B" >/dev/null 2>&1 || useradd --system --create-home --home-dir "$BASE" --shell /bin/bash "$B" || exit 1
mkdir -p "$HOME_B" && chown "$B:" "$BASE" "$HOME_B" && chmod 700 "$BASE" "$HOME_B" || exit 1
# A browser from before the split: stop it and take its sign-ins along.
pkill -f checkme_browser_daemon.py; pkill -f "$OLD/"; sleep 0.5
for d in profile spaces; do
  if [ -d "$OLD/$d" ] && [ ! -L "$OLD/$d" ] && [ ! -e "$HOME_B/$d" ]; then mv "$OLD/$d" "$HOME_B/$d"; fi
done
[ -L "$OLD" ] || rm -rf "$OLD"
find "$HOME_B" -name 'Singleton*' -delete 2>/dev/null
chown -R -h "$B:" "$HOME_B"
rm -f /tmp/checkme-browser.png /tmp/checkme_browser_config.json /tmp/checkme_cmd_*.json
[ -L /tmp/checkme-downloads ] && rm -f /tmp/checkme-downloads
mkdir -p /tmp/checkme-downloads && chown -R -h "$B:" /tmp/checkme-downloads && chmod 777 /tmp/checkme-downloads

# The browser may open a file it is told to upload from the desktop user's home (not list what is there).
UH="$(getent passwd "$U" | cut -d: -f6)"; [ -d "$UH" ] && chmod o+x "$UH"

# Nothing root or the browser runs may be writable by the desktop user.
chown -R -h root:root /usr/local && chmod -R go-w /usr/local
mkdir -p "$LIB" && chmod 755 "$LIB"
echo @INSTALLER@ | base64 -d > "$LIB/installer.py" && chmod 755 "$LIB/installer.py" || exit 1
echo @SHIM@ | base64 -d > "$LIB/shim" && chmod 755 "$LIB/shim" || exit 1
for n in sudo apt apt-get; do ln -sf "$LIB/shim" "/usr/local/bin/$n"; done
pkill -u root -f "$LIB/installer.py"; installer

for g in sudo admin wheel root disk docker lxd kvm shadow; do gpasswd -d "$U" "$g" >/dev/null 2>&1; done
passwd -l root >/dev/null 2>&1
# The last rule that matches wins, so this one goes at the very end of the main file.
if [ -f /etc/sudoers ]; then
  sed -i '/# lumio$/d' /etc/sudoers && printf '\n%s ALL=(ALL:ALL) !ALL # lumio\n' "$U" >> /etc/sudoers || exit 1
fi
closed || exit 1
echo "@VERSION@" > "$LIB/ready"
echo separated
'''


def setup_command(user: str, workdir: str) -> str:
    script = _SETUP
    for key, value in {
        "PATH": SAFE_PATH, "USER": user, "BROWSER_USER": BROWSER_USER, "BASE": BROWSER_BASE, "BROWSER_HOME": BROWSER_HOME, "LIB": LIB,
        "WORKDIR": workdir, "VERSION": VERSION, "INSTALLER": _b64(INSTALLER), "SHIM": _b64(SHIM),
    }.items():  # fmt: skip
        script = script.replace(f"@{key}@", value)
    return f"echo {base64.b64encode(script.encode()).decode()} | base64 -d | bash"
