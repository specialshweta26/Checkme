"""The installer and the sudo stand-in on the cloud computer (app/connectors/box_users.py)."""

import base64
import re
import subprocess

from app.connectors import box_users


def _installer(ran):
    space: dict = {}
    code = box_users.INSTALLER.split("if os.path.exists(SOCKET):")[0]
    exec(compile(code, "installer", "exec"), space)  # noqa: S102 - our own program, without its socket loop
    space["run"] = lambda *cmd: (ran.append(cmd), (0, ""))[1]
    return space["answer"]


def test_the_installer_only_updates_and_installs_named_packages():
    ran: list = []
    answer = _installer(ran)
    for bad in (["/tmp/evil.deb"], ["./x.deb"], ["-o=Dpkg::Pre-Invoke::=id"], ["curl-"], ["jq", "a b"], [], "jq", [None], ["jq\n"]):
        assert answer({"action": "install", "packages": bad})[0] != 0, bad
    assert answer({"action": "remove", "packages": ["curl"]})[0] != 0
    assert not [c for c in ran if c[0] == "apt-get"]
    assert answer({"action": "install", "packages": ["jq", "libssl3:amd64", "g++"]})[0] == 0
    assert ran[-1][:2] == ("apt-get", "install") and "--no-remove" in ran[-1] and ran[-1][-4:] == ("--", "jq", "libssl3:amd64", "g++")
    assert answer({"action": "update"})[0] == 0


def test_the_setup_script_is_complete_and_valid():
    script = base64.b64decode(box_users.setup_command("user", "/home/daytona").split()[1]).decode()
    assert not re.findall(r"@[A-Z_]+@", script)
    assert subprocess.run(["bash", "-n"], input=script, text=True, capture_output=True).returncode == 0
    for program in (box_users.INSTALLER, box_users.SHIM):
        compile(program, "program", "exec")
