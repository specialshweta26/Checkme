"""Tool-output compression by content type (app/agent/compress, docs/OPENHUMAN_PARITY.md group 2a)."""

from __future__ import annotations

import json
from types import SimpleNamespace

from app.agent import compress
from app.agent.compress import compressors as c
from app.agent.compress.detect import CODE, DIFF, HTML, JSON, LOG, SEARCH, TEXT, detect


def _ctx():
    return SimpleNamespace(results=[], compression={}, user=SimpleNamespace(id=None), query="find the timeout error",
                           route_query="")  # fmt: skip


def test_detect_kinds():
    assert detect(json.dumps([{"a": 1}] * 400)) == JSON
    assert detect("diff --git a/x b/x\nindex 1..2\n--- a/x\n+++ b/x\n@@ -1 +1 @@\n-a\n+b\n" * 50) == DIFF
    assert detect("<!doctype html><html><body>" + "<p>hi</p>" * 400 + "</body></html>") == HTML
    assert detect("\n".join(f"src/app/f{i}.py:{i}:    timeout = 3" for i in range(200))) == SEARCH
    assert detect("\n".join(f"2026-12-18 10:00:{i % 60:02d} INFO worker started job {i}" for i in range(200))) == LOG
    code = "\n".join(["import os", "", "def f(x):", "    return x", "", "class A:", "    def g(self):", "        pass"] * 40)
    assert detect(code) == CODE
    assert detect("The quick brown fox jumps over the lazy dog. " * 300) == TEXT


def test_tool_name_prior():
    out = "\n".join(f"line {i} ok" for i in range(300))
    assert detect(out, "run_checks") == LOG
    # A diff tool whose output isn't a diff isn't forced to be one.
    assert detect("The quick brown fox. " * 200, "git_diff") == TEXT


def test_json_table_is_lossless():
    rows = [{"id": i, "name": f"item {i}", "status": "ok", "qty": i * 2} for i in range(50)]
    text = json.dumps({"items": rows}, indent=2)
    got = compress.compress(text, "some_tool")
    assert got is not None and not got.lossy and got.kind == JSON
    data = json.loads(got.text)
    table = data["items"]
    assert table["columns"] == ["id", "name", "status", "qty"]
    assert len(table["rows"]) == 50 and table["rows"][7] == [7, "item 7", "ok", 14]
    assert got.after < got.before / 2


def test_json_long_table_keeps_head_tail_and_errors():
    rows = [{"id": i, "msg": "fine", "n": i} for i in range(2000)]
    rows[1000]["msg"] = "ERROR: disk full"
    got = compress.compress(json.dumps(rows), "list_events")
    assert got is not None and got.lossy
    table = json.loads(got.text)
    ids = [r[0] for r in table["rows"]]
    assert ids[:3] == [0, 1, 2] and ids[-1] == 1999 and 1000 in ids
    assert table["rows_total"] == 2000 and table["rows_omitted"] > 1900


def test_exact_and_lossless_only_tools():
    rows = [{"id": i, "v": "x" * 50} for i in range(3000)]
    text = json.dumps(rows)
    assert compress.compress(text, "inspect_result") is None
    got = compress.compress(text, "call_tool")  # connector data: tabled, never cut
    assert got is not None and not got.lossy and len(json.loads(got.text)["rows"]) == 3000
    html = "<html><body>" + "<div class='x'><p>Hello world</p></div>" * 300 + "</body></html>"
    assert compress.compress(html, "browser_snapshot") is None  # the live page: lossy changes are not allowed


def test_html_to_text_keeps_content_and_links():
    page = ("<html><head><style>.a{}</style><script>var x=1;</script></head><body><nav>Menu</nav>"
            + "<p>Price &amp; stock</p><a href='https://example.com/p/1'>Product one</a>" * 60
            + "<table><tr><td>A</td><td>B</td></tr></table></body></html>")  # fmt: skip
    got = compress.compress(page, "fetch_page")
    assert got is not None and got.kind == HTML and got.lossy
    assert "Price & stock" in got.text and "var x" not in got.text and ".a{}" not in got.text
    assert "Product one -> https://example.com/p/1" in got.text


def test_log_keeps_errors_dedupes_and_strips_ansi():
    lines = ["\x1b[32mstarting\x1b[0m"] + [f"step {i} done" for i in range(500)]
    lines[250] = "Traceback (most recent call last): ValueError: bad input"
    lines += ["heartbeat"] * 100
    got = compress.compress("\n".join(lines), "run_tests")
    assert got is not None and got.kind == LOG and got.lossy
    assert "ValueError: bad input" in got.text and "\x1b[" not in got.text
    assert "repeated 99 more times" in got.text and "lines ...]" in got.text


def test_search_groups_by_file_and_ranks_by_query():
    hits = []
    for f in range(60):
        for line in range(12):
            body = "raise TimeoutError" if line == 9 else "x = 1"
            hits.append(f"src/m{f}.py:{line}:{body}")
    got = c.compress_search("\n".join(hits), "timeout error")
    text, lossy = got
    assert lossy and "720 hits in 60 files" in text
    assert "src/m0.py (12 hits)" in text and "9: raise TimeoutError" in text
    assert "[+20 more files" in text


def test_diff_keeps_changes_and_summarises_lockfiles():
    diff = ["diff --git a/app.py b/app.py", "--- a/app.py", "+++ b/app.py", "@@ -1,30 +1,30 @@"]
    diff += [f" same {i}" for i in range(20)] + ["-old line", "+new line"] + [f" same {i}" for i in range(20)]
    diff += ["diff --git a/pnpm-lock.yaml b/pnpm-lock.yaml", "@@ -1 +1 @@"] + ["+dep"] * 400 + ["-dep"] * 100
    got = compress.compress("\n".join(diff), "git_diff")
    assert got is not None and got.kind == DIFF
    assert "-old line" in got.text and "+new line" in got.text and "unchanged lines" in got.text
    assert "[lockfile pnpm-lock.yaml: +400/-100 lines]" in got.text


def test_code_keeps_signatures_and_markers():
    body = "\n".join(f"        y = y + {i}" for i in range(40))
    fn = "def f{n}(x):\n    y = x\n    for i in range(3):\n" + body + "\n        # TODO: speed up\n    return y\n"
    code = "import os\nfrom a import b\n\n" + "\n".join(fn.format(n=n) for n in range(10))
    got = compress.compress(code, "read_file")
    assert got is not None and got.kind == CODE
    assert "def f3(x):" in got.text and "import os" in got.text and "TODO: speed up" in got.text
    assert "lines ..." in got.text


def test_small_output_and_no_gain_pass_through():
    assert compress.compress("short", "x") is None
    dense = "".join(chr(65 + (i * 7) % 26) for i in range(3000))  # one long line of text with nothing to drop
    assert compress.compress(dense, "x") is None


def test_apply_stores_original_and_footer_reads_it_back():
    from app.agent.deep import inspect_user_result

    ctx = _ctx()
    ctx.results.append({"result_id": "r1", "tool_name": "call_tool", "data": {"rows": [1, 2]}})
    log = "\n".join(f"line {i}" for i in range(400)) + "\nERROR timeout talking to db\n" + "\n".join(f"tail {i}" for i in range(100))
    out = compress.apply(ctx, "run_tests", log, model="")
    assert out != log and 'inspect_result(result_id="r2", path="lines"' in out
    assert ctx.compression["events"] == 1 and ctx.compression["tokens_saved"] > 0
    assert ctx.compression["by_kind"]["log"] > 0
    back = inspect_user_result(ctx, "r2", path="lines", offset=200, limit=5)
    assert back["data"]["items"] == ["line 200", "line 201", "line 202", "line 203", "line 204"]
    # Without a result_id, inspect_result still reads the latest connector result, not the stored original.
    assert inspect_user_result(ctx)["result_id"] == "r1"


def test_apply_without_store_keeps_original():
    ctx = SimpleNamespace(compression={}, user=None, query="")
    log = "\n".join(f"line {i}" for i in range(400))
    assert compress.apply(ctx, "run_tests", log) == log


def test_middleware_compresses_tool_message():
    import asyncio

    from langchain_core.messages import ToolMessage

    ctx = _ctx()
    mw = compress.middleware(ctx)
    assert mw is not None
    rows = json.dumps([{"id": i, "name": f"n{i}", "ok": True} for i in range(200)], indent=2)
    request = SimpleNamespace(tool_call={"name": "list_things", "args": {}, "id": "t1"})

    async def handler(_req):
        return ToolMessage(content=rows, tool_call_id="t1", name="list_things")

    msg = asyncio.run(mw.awrap_tool_call(request, handler))
    assert len(msg.content) < len(rows) / 2 and json.loads(msg.content)["columns"] == ["id", "name", "ok"]
    assert ctx.compression["events"] == 1


def test_lossy_json_original_is_stored_parsed():
    from app.agent.deep import inspect_user_result

    ctx = _ctx()
    rows = [{"id": i, "msg": "fine", "n": i} for i in range(2000)]
    out = compress.apply(ctx, "list_events", json.dumps(rows))
    assert 'inspect_result(result_id="r1", path=' in out
    back = inspect_user_result(ctx, "r1", path="1500")
    assert back["data"]["items"]["id"] == 1500
