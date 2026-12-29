"""Scheduled and event jobs on the user's own server (docs/SERVER_RUNNER.md)."""

from __future__ import annotations

import base64
import importlib.util
import pathlib
import types

import pytest

from app.connectors import daytona_box, server_box

ROW = types.SimpleNamespace(user_id="user-1")


@pytest.fixture
def configured(monkeypatch):
    s = types.SimpleNamespace(
        server_runner_url="https://runner.test", server_runner_token="t" * 40, server_runner_jobs=True, computer_backend="e2b"
    )
    monkeypatch.setattr(server_box, "get_settings", lambda: s)
    monkeypatch.setattr(daytona_box, "get_settings", lambda: s)
    return s


def test_only_unattended_jobs_use_the_server(configured):
    for kind, client, expected in [
        ("scheduled", "", True),
        ("event", "", True),
        ("chat", "", False),
        ("delegate", "", False),
        ("scheduled", "desktop", False),  # started from the desktop app: stays on that computer
    ]:
        token = server_box.begin_job(kind, client)
        assert server_box.active() is expected, (kind, client)
        server_box.end_job(token)
        assert not server_box.active()


def test_no_server_configured_keeps_today_behaviour(configured):
    configured.server_runner_url = ""
    assert server_box.begin_job("scheduled") is None
    assert not server_box.active()
    assert daytona_box._use_e2b() is True


async def test_an_active_job_gets_the_server_computer(configured, monkeypatch):
    async def ok():
        return True

    calls = []

    async def post(path, body, timeout=90):
        calls.append((path, body))
        return {"ok": True}

    monkeypatch.setattr(server_box, "healthy", ok)
    monkeypatch.setattr(server_box, "_post", post)
    token = server_box.begin_job("scheduled")
    try:
        assert daytona_box._use_e2b() is False
        _client, computer = await daytona_box._ensure_sandbox(ROW)
        assert computer.provider == "server" and computer.user_cwd == "/home/daytona"
        assert calls[0][0] == "/v1/ensure" and calls[0][1]["box"] == server_box.box_key("user-1")
        _c, existing = await daytona_box._existing_sandbox(ROW)
        assert existing.provider == "server"
    finally:
        server_box.end_job(token)


def test_box_keys_are_per_user_and_hide_the_id():
    a, b = server_box.box_key("user-1"), server_box.box_key("user-2")
    assert a != b and len(a) == 32 and "user" not in a


async def test_process_and_files_speak_the_runner_api(monkeypatch):
    sent = []

    async def post(path, body, timeout=90):
        sent.append((path, body))
        if path == "/v1/exec":
            return {"exit_code": 3, "result": "out"}
        if path == "/v1/read":
            return {"data": base64.b64encode(b"hello").decode()}
        if path == "/v1/list":
            return {"entries": [{"name": "a", "is_dir": True}]}
        return {"ok": True}

    monkeypatch.setattr(server_box, "_post", post)
    computer = server_box.ServerComputer("user-1")
    res = await computer.process.exec("nohup python3 x.py &", timeout=10)
    assert res.exit_code == 3 and res.result == "out" and res.stdout == "out"
    assert sent[0][1]["command"] == "setsid nohup python3 x.py &"  # background jobs outlive the call
    assert sent[0][1]["cwd"] == "/home/daytona"
    assert await computer.fs.download_file("/home/daytona/f") == b"hello"
    await computer.fs.upload_file(b"\x00bin", "/home/daytona/g")
    assert base64.b64decode(sent[-1][1]["data"]) == b"\x00bin"
    entries = await computer.fs.list_files("/home/daytona")
    assert entries[0].name == "a" and entries[0].is_dir
    assert computer.process.sandbox_id.startswith("server-")


@pytest.fixture
def routed(configured, monkeypatch):
    """call_daytona with a fake computer: records where each call ran."""
    log: list[tuple[str, bool]] = []
    outcomes: dict[str, object] = {}

    async def fake_call(row, name, args):
        on_server = server_box.active()
        log.append((name, on_server))
        out = outcomes.get((name, on_server))
        if isinstance(out, Exception):
            raise out
        return out if out is not None else {"ok": True}

    carried = []

    async def fake_carry(src, dst):
        carried.append((src.provider, getattr(dst, "provider", "")))
        return "copied"

    async def fake_ensure(row):
        if server_box.active():
            return None, server_box.existing_sandbox(row)
        return None, types.SimpleNamespace(provider="e2b")

    signed_in = []

    async def has_sign_ins(row):
        return bool(signed_in)

    monkeypatch.setattr(daytona_box, "_has_sign_ins", has_sign_ins)
    monkeypatch.setattr(daytona_box, "_call_computer", fake_call)
    monkeypatch.setattr(daytona_box, "_ensure_sandbox", fake_ensure)
    monkeypatch.setattr(server_box, "carry_files", fake_carry)
    token = server_box.begin_job("scheduled")
    yield types.SimpleNamespace(log=log, outcomes=outcomes, carried=carried, signed_in=signed_in)
    server_box.end_job(token)


async def test_scripts_files_and_headless_browsing_stay_on_the_server(routed):
    for tool in ("exec", "run_code", "write_file", "browse_open", "browser_act"):
        await daytona_box.call_daytona(ROW, tool, {})
    assert all(on for _n, on in routed.log)
    assert server_box.place().steps == {"server": 5, "cloud": 0}
    assert "Ran on your server (5" in server_box.describe(server_box.place())


async def test_commands_move_to_the_cloud_when_the_user_has_saved_sign_ins(routed):
    routed.signed_in.append("portal.example.com")
    await daytona_box.call_daytona(ROW, "browse_open", {})
    await daytona_box.call_daytona(ROW, "exec", {})
    assert routed.log == [("browse_open", True), ("exec", False)]


async def test_a_desktop_step_moves_the_job_with_its_files(routed):
    await daytona_box.call_daytona(ROW, "exec", {})
    out = await daytona_box.call_daytona(ROW, "computer_act", {"actions": [{"type": "click"}]})
    await daytona_box.call_daytona(ROW, "exec", {})
    assert routed.log == [("exec", True), ("computer_act", False), ("exec", False)]  # the rest of the job stays on E2B
    assert routed.carried == [("server", "e2b")]
    assert "moved from your server" in out["computer_note"] and "copied" in out["computer_note"]
    assert "then moved to the cloud computer" in server_box.describe(server_box.place())


async def test_a_blocked_site_is_retried_on_the_cloud_computer(routed):
    routed.outcomes[("browse_open", True)] = {"ok": True, "read_only": True, "live_site_blocked": "Cloudflare"}
    routed.outcomes[("browse_open", False)] = {"ok": True, "title": "Real page"}
    out = await daytona_box.call_daytona(ROW, "browse_open", {"url": "https://example.com"})
    assert routed.log == [("browse_open", True), ("browse_open", False)]
    assert out["title"] == "Real page" and "blocked" in out["computer_note"]


async def test_a_down_server_moves_the_job_without_waiting_on_a_copy(routed):
    routed.outcomes[("exec", True)] = server_box.ServerUnavailable("the server did not answer")
    out = await daytona_box.call_daytona(ROW, "exec", {})
    assert routed.log == [("exec", True), ("exec", False)]
    assert routed.carried == []
    assert "not available" in out["computer_note"]


async def test_chat_turns_never_touch_the_server(configured, monkeypatch):
    seen = []

    async def fake_call(row, name, args):
        seen.append(server_box.active())
        return {"ok": True}

    monkeypatch.setattr(daytona_box, "_call_computer", fake_call)
    await daytona_box.call_daytona(ROW, "exec", {})
    assert seen == [False]


# --- the runner on the VM -----------------------------------------------------------------------------------------


def _runner(monkeypatch, token="k" * 40):
    monkeypatch.setenv("RUNNER_TOKEN", token)
    path = pathlib.Path(__file__).resolve().parents[2] / "runner" / "runner.py"
    spec = importlib.util.spec_from_file_location("lumio_runner_under_test", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_runner_needs_the_token(monkeypatch):
    r = _runner(monkeypatch)
    assert r.authorized("Bearer " + "k" * 40)
    assert not r.authorized("Bearer wrong")
    assert not r.authorized("k" * 40)
    monkeypatch.setattr(r, "TOKEN", "")
    assert not r.authorized("Bearer ")


def test_runner_refuses_bad_box_keys_and_relative_paths(monkeypatch):
    r = _runner(monkeypatch)
    for key in ("", "../x", "ABC", "a" * 8, "lumio-box-x"):
        with pytest.raises(r.RunnerError) as err:
            r.handle("/v1/exec", {"box": key, "command": "id"})
        assert err.value.status == 400
    with pytest.raises(r.RunnerError):
        r.box_path("etc/passwd")


def test_runner_boxes_are_locked_down(monkeypatch):
    r = _runner(monkeypatch)
    args = r.run_args("a" * 32)
    joined = " ".join(args)
    for flag in ("--cap-drop ALL", "--security-opt no-new-privileges", "--user daytona", "--init", "--pids-limit", "--memory"):
        assert flag in joined
    assert f"lumio-home-{'a' * 32}:/home/daytona" in joined
    assert "--privileged" not in joined and "docker.sock" not in joined
    assert r.clean_env({"OK_NAME": "1", "bad name": "x", "A;rm": "y"}) == ["-e", "OK_NAME=1"]


async def test_uncertain_exec_is_not_automatically_replayed(monkeypatch):
    import httpx

    async def timeout(*a, **k):
        raise httpx.ReadTimeout("response lost")

    monkeypatch.setattr(httpx.AsyncClient, "post", timeout)
    with pytest.raises(server_box.UncertainExecution):
        await server_box._post("/v1/exec", {})
    with pytest.raises(server_box.ServerUnavailable):
        await server_box._post("/v1/ensure", {})
