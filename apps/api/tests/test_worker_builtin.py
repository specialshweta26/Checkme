import base64
import io
import json
import os
import subprocess
import sys
from types import SimpleNamespace as S

import pytest
from app.jobs import builtin
from app.jobs.builtin_child import operate, expression


def context(kind="scheduled"):
    return S(job=S(kind=kind, meta={}, id="test", user_id="mine"), user=S(id="mine"), used_tools=[], attachments=[])


def test_math():
    assert expression("print(sum(i*i for i in range(1,118)))", True) == 540735
    assert expression("print(sum(x**2 for x in range(118)))", True) == 540735
    assert expression("10*(7+5)/3") == 40
    assert operate(dict(operation="sum_squares", first=-1, last=1), "")["value"] == 2


@pytest.mark.parametrize("raw", ["print(open('secret'))", "print(2**999999)", "print(True)", "print(x.y)",
                                  "print(sum(i*j for i in range(10)))", "print(1); print(2)",
                                  "print(sum(i*i for i in range(10) if i))", "print('a'*500)"])
def test_no_dynamic_execution(raw):
    with pytest.raises((SyntaxError, ValueError)):
        expression(raw, True)


def test_table_operations():
    data = "team,amount\nA,3\nA,5\nB,9\n"
    for name, expected in [("sum", "8"), ("average", "4"), ("count", "2"), ("min", "3"), ("max", "5")]:
        out = operate(dict(operation=name, format="csv", column="amount", group_by="team"), data)
        assert out["groups"]["A"] == {"count": 2, "value": expected}
    assert operate(dict(operation="filter", where={"id": "2"}), '[{"id":1},{"id":2}]') == {"rows": [{"id": 2}]}
    with pytest.raises(ValueError):
        operate(dict(operation="sum", column="x"), '[{"x":"NaN"}]')


def test_files():
    from openpyxl import load_workbook
    from pypdf import PdfReader
    rows = '[{"name":"=1+1","amount":5}]'
    book = load_workbook(io.BytesIO(base64.b64decode(operate(dict(operation="xlsx"), rows)["file"])))
    assert book.active["A2"].data_type == "s" and book.active["B2"].value == 5
    doc = PdfReader(io.BytesIO(base64.b64decode(operate(dict(operation="pdf"), rows)["file"])))
    assert "amount: 5" in doc.pages[0].extract_text()


async def test_access_and_limits(monkeypatch):
    assert not builtin.tools(context("chat"))
    ctx = context()
    ctx.job.meta["client"] = "desktop"
    assert not builtin.tools(ctx)
    ctx = context("event")
    for key in ("other/file.csv", "mine/../other/file.csv"):
        assert "error" in await builtin.execute(ctx, {"operation":"count"}, upload_key=key)
    assert "error" in await builtin.invoke({"operation":"count"}, b"0" * (builtin.LIMIT+1))
    ctx.job.user_id = "other"
    assert not builtin.eligible(ctx)


@pytest.mark.parametrize("kind", ["event", "scheduled"])
async def test_safe_print_and_sandbox_fallback(monkeypatch, kind):
    from app.agent import computer_harness
    calls = []
    async def sandbox(ctx, tool, args):
        calls.append(tool)
        return {"stdout": "sandbox"}
    async def local(spec, payload):
        try:
            return operate(spec, payload.decode())
        except ValueError:
            return {"error": "unsupported"}
    monkeypatch.setattr(computer_harness, "run_computer", sandbox)
    monkeypatch.setattr(builtin, "invoke", local)
    ctx = context(kind)
    out = await computer_harness.run_code(ctx, "print(sum(i*i for i in range(1,118)))")
    assert out["stdout"] == "540735\n" and not calls and ctx.job._builtin_used
    await computer_harness.run_code(ctx, "print(sorted([2,1]))")
    assert calls == ["run_code"]
    tool = builtin.tools(ctx)[0]
    assert json.loads(await tool.ainvoke({"operation":"sum_squares","last":117}))["value"] == 540735


@pytest.mark.skipif(sys.platform != "linux", reason="production Linux runtime")
def test_linux_isolation():
    code = """
import os, socket, runpy, sys
m=runpy.run_path(sys.argv[1])
m['restrict']()
assert 'HOME' not in os.environ
for action in (lambda: open('/etc/passwd'), socket.socket, os.fork):
    try:
        action()
    except PermissionError:
        continue
    raise AssertionError('unexpected access')
"""
    opts = {"user":65534,"group":65534,"extra_groups":[]} if os.geteuid()==0 else {}
    import tempfile
    with tempfile.NamedTemporaryFile(suffix=".py") as script:
        script.write(builtin.CHILD.read_bytes())
        script.flush()
        os.chmod(script.name, 0o644)
        subprocess.run([sys.executable, "-I", "-B", "-c", code, script.name], env={}, timeout=10, check=True, **opts)


def test_workflow_scope():
    ctx = S(job=None, user=S(id="mine"))
    assert not builtin.eligible(ctx)
    token = builtin.workflow.set(("mine", "run"))
    try:
        assert builtin.eligible(ctx)
        assert not builtin.eligible(S(job=None, user=S(id="different")))
    finally:
        builtin.workflow.reset(token)


async def test_privileged_launcher_uses_standard_subprocess(monkeypatch):
    def run(cmd, **kw):
        assert kw["user"] == kw["group"] == 65534 and kw["extra_groups"] == []
        assert kw["env"] == {} and kw["close_fds"] and kw["timeout"] < 30
        return subprocess.CompletedProcess(cmd, 0, stdout=b'{"value":540735}')
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    monkeypatch.setattr(subprocess, "run", run)
    assert await builtin.invoke({"operation":"sum_squares","first":1,"last":117}, b"") == {"value":540735}
