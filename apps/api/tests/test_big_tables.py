"""Big tables (docs/LLD.md "Big tables"): a sample and the columns first, narrowed at the source; a big fetched table
goes to a file on the computer for a script, never row by row through the model."""

from __future__ import annotations

import json
import uuid
from types import SimpleNamespace

import pytest

from app.agent import computer_harness, deep
from app.config import get_settings


def _row(i: int) -> list:
    return [f"2026-11-{1 + i % 24:02d}", "Online" if i % 2 else "Store", "BrandA", "SKU-%d" % (i % 50), 1, 1999.0]


def _page(offset: int, limit: int, total: int) -> dict:
    rows = [_row(i) for i in range(offset, min(offset + limit, total))]
    return {"ok": True, "totalRows": total, "returnedRows": len(rows), "offset": offset, "limit": limit,
            "hasMore": offset + len(rows) < total, "data": rows}  # fmt: skip


def _setup(monkeypatch, total, computer=True):
    calls, files = [], {}

    async def invoke(db, user, conn, tool_name, args, attachments=None):
        calls.append(dict(args))
        return _page(int(args.get("offset", 0)), min(int(args.get("limit", 500)), 500), total)

    async def write_bytes(ctx, path, data):
        files[path] = json.loads(data)
        return {"ok": True, "path": "/home/user/" + path}

    async def no_usage(*a, **k):
        return None

    monkeypatch.setattr(deep, "invoke_named", invoke)
    monkeypatch.setattr(deep, "bump_usage", no_usage)
    monkeypatch.setattr(computer_harness, "write_bytes", write_bytes)
    monkeypatch.setattr(get_settings(), "big_table_rows", 2000)
    monkeypatch.setattr(get_settings(), "table_file_rows", 300)
    hit = SimpleNamespace(tool_name="srv__get_sku_daily", read_only=True, destructive=False, connector_name="Gateway",
                          schema={"type": "object", "properties": {"brand": {"type": "string"}, "channel": {"type": "string"},
                                                                   "from_date": {"type": "string"}, "to_date": {"type": "string"},
                                                                   "offset": {"type": "integer"}, "limit": {"type": "integer"}}})  # fmt: skip

    async def load(db, conns, wanted):
        return [hit] if ("gw", hit.tool_name) in wanted else []

    monkeypatch.setattr(deep, "load_named", load)
    conn = SimpleNamespace(kind="mcp", server_url="https://gw.example.test/mcp", alias="", name="Gateway", server_key="mcp:gw",
                           id="c1", health="ok", slug="gw", provider="mcp")  # fmt: skip
    conns = {"gw": conn}
    if computer:
        conns["computer"] = SimpleNamespace(slug="computer", kind="builtin", provider="daytona", server_url="", name="Computer", alias="")
    ctx = deep.RunContext(db=object(), user=SimpleNamespace(id="u1", timezone="Asia/Kolkata"), connectors=conns, auto_confirm=True,
                          query="product wise sales across channels nov mtd")  # fmt: skip
    return ctx, calls, files


async def test_a_big_table_comes_back_as_a_sample_with_its_filters(monkeypatch):
    ctx, calls, files = _setup(monkeypatch, total=104255)
    out = await deep.call_user_tool(ctx, "gw", "srv__get_sku_daily", {"from_date": "2026-11-01", "to_date": "2026-11-24"})
    assert out["big_table"] and out["total_rows"] == 104255 and len(out["sample_rows"]) == 8
    assert {"brand", "channel"} <= set(out["parameters"]["properties"]) and "filters" in out["next"]
    assert len(calls) == 1 and not files  # nothing read beyond the first page


async def test_a_narrowed_call_reads_every_page_and_keeps_it_inside_lumio(monkeypatch):
    ctx, calls, files = _setup(monkeypatch, total=1200)
    out = await deep.call_user_tool(ctx, "gw", "srv__get_sku_daily", {"brand": "BrandA", "from_date": "2026-11-01"})
    assert not files and ctx.results[-1]["data"]["data"] == [_row(i) for i in range(1200)]  # every row, in order
    assert len(json.dumps(out)) < 20000  # the model gets the first rows, not all of them


async def test_a_look_at_a_few_rows_does_not_read_the_whole_table(monkeypatch):
    ctx, calls, files = _setup(monkeypatch, total=1200)
    out = await deep.call_user_tool(ctx, "gw", "srv__get_sku_daily", {"from_date": uuid.uuid4().hex, "limit": 5})
    assert out["big_table"] and out["total_rows"] == 1200 and len(calls) == 1
    from app.agent import table_store

    assert len(await table_store.whole(ctx, ctx.results[-1])) == 1200 and len(calls) <= 5  # in full pages, not 5 rows each


async def test_asking_for_a_big_table_again_points_at_the_one_already_here(monkeypatch):
    from app.agent import table_store

    ctx, calls, files = _setup(monkeypatch, total=2600)
    own = uuid.uuid4().hex
    for args in ({}, {"offset": 500, "limit": 100}, {"channel": "Online"}):
        out = await deep.call_user_tool(ctx, "gw", "srv__get_sku_daily", {"from_date": own, **args})
        assert out["big_table"]
    page, ignored = ctx.results[1]["data"], ctx.results[2]["data"]
    assert page["same_table_as"] == ignored["same_table_as"] == "r1"
    assert "already have as r1" in page["next"] and "source ignores them" in ignored["next"]
    assert len(calls) == 3 and not files  # no page-by-page reading, no computer
    later = await table_store.whole(ctx, ctx.results[1])  # a sample that began at row 500 is still read from row 0
    assert len(later) == 2600 and not later.truncated
    read = len(calls)
    assert await table_store.whole(ctx, ctx.results[0]) is later and len(calls) == read  # one table, one read


async def test_without_a_computer_the_table_comes_back_as_before(monkeypatch):
    ctx, calls, files = _setup(monkeypatch, total=1200, computer=False)
    out = await deep.call_user_tool(ctx, "gw", "srv__get_sku_daily", {"brand": "BrandA"})
    assert "saved_to_computer" not in out and not files


async def test_a_small_table_is_answered_whole(monkeypatch):
    ctx, calls, files = _setup(monkeypatch, total=120)
    out = await deep.call_user_tool(ctx, "gw", "srv__get_sku_daily", {"brand": "BrandA"})
    assert len(out["data"]) == 120 and not files


async def test_a_few_very_wide_rows_go_to_a_file_too(monkeypatch):
    ctx, calls, files = _setup(monkeypatch, total=0)

    async def invoke(db, user, conn, tool_name, args, attachments=None):
        return {"rows": [{"sku": f"S{i}", "notes": "x" * 2000} for i in range(60)]}  # small count, too big to read inline

    monkeypatch.setattr(deep, "invoke_named", invoke)
    out = await deep.call_user_tool(ctx, "gw", "srv__get_sku_daily", {"brand": "BrandA"})
    assert out["rows"] == 60 and out["saved_to_computer"] and out["columns"] == ["sku", "notes"]


async def test_the_server_keeps_only_a_sample_once_a_table_spills_to_files():
    from app.agent import tables

    written = {}

    async def write(part, rows):
        written[part] = rows
        return {"ok": True}

    spool = tables.SpoolRows(write, keep=300)
    for start in range(0, 5000, 500):
        spool.extend([[i] for i in range(start, start + 500)])
    assert await spool.flush() and spool.spilled and len(spool) == 5000
    assert spool.buffer == [] and len(spool.sample) == 8 and len(list(spool)) == 8  # nothing else held in memory
    assert [r for p in sorted(written) for r in written[p]] == [[i] for i in range(5000)]


async def test_a_small_table_stays_in_memory_and_writes_nothing():
    from app.agent import tables

    async def write(part, rows):
        raise AssertionError("must not write")

    spool = tables.SpoolRows(write, keep=300)
    spool.extend([[1], [2], [3]])
    assert not spool.spilled and list(spool) == [[1], [2], [3]] and await spool.flush()


async def test_table_to_computer_reads_a_big_table_whole_without_a_sample_first(monkeypatch):
    ctx, calls, files = _setup(monkeypatch, total=2600)
    ctx.force_full_table = True
    try:
        out = await deep.call_user_tool(ctx, "gw", "srv__get_sku_daily", {"from_date": "2026-11-01"})
    finally:
        ctx.force_full_table = False
    assert out["rows"] == 2600 and out["saved_to_computer"] and sum(len(v) for v in files.values()) == 2600


async def test_table_to_computer_saves_even_a_small_table(monkeypatch):
    ctx, calls, files = _setup(monkeypatch, total=40)
    ctx.force_full_table = True
    try:
        out = await deep.call_user_tool(ctx, "gw", "srv__get_sku_daily", {"brand": "BrandA"})
    finally:
        ctx.force_full_table = False
    assert out["rows"] == 40 and out["saved_to_computer"]


async def test_wide_numeric_inventory_keeps_totals_without_a_computer(monkeypatch):
    ctx, calls, files = _setup(monkeypatch, total=0)
    ctx.query = "inventory left today"

    async def invoke(db, user, conn, tool_name, args, attachments=None):
        return {"rows": [{"units": i, "notes": "x"*1500} for i in range(60)]}

    monkeypatch.setattr(deep, "invoke_named", invoke)
    out = await deep.call_user_tool(ctx, "gw", "srv__get_sku_daily", {"brand": "BrandA"})
    assert not files and "saved_to_computer" not in out
    assert sum(row["units"] for row in ctx.results[-1]["data"]["rows"]) == sum(range(60))
    assert "column_totals" in json.dumps(out)


# --- totals and scripts over a table shown as a sample, without a computer (the Cocoblu question) -------------------


async def _sampled(monkeypatch, total=2600):
    ctx, calls, files = _setup(monkeypatch, total=total, computer=False)
    args = {"from_date": "2026-11-01", "brand": uuid.uuid4().hex}  # its own read: the read cache outlives a test
    out = await deep.call_user_tool(ctx, "gw", "srv__get_sku_daily", args)
    assert out["big_table"] and "aggregate_result" in out["next"] and "compute_table" in out["next"]
    return ctx, calls, ctx.results[-1]["result_id"]


async def test_totals_of_a_sampled_table_read_every_row_once(monkeypatch):
    from app.agent import table_store, tables

    ctx, calls, rid = await _sampled(monkeypatch)
    rec = ctx.results[-1]
    store = await table_store.whole(ctx, rec)
    assert len(store) == 2600 and len(store.sample) == 8 and not store.truncated
    out = tables.aggregate(rec["data"], {"1": "online"}, ["3"], ["4", "5"], 3, rows=store)
    assert out["rows_in_table"] == 2600 and out["rows_matched"] == 1300 and out["totals"]["4"] == 1300
    assert len(out["groups"]) == 3 and out["groups_total"] == 25
    read = len(calls)
    assert await table_store.whole(ctx, rec) is store and len(calls) == read  # asked again: no second read
    assert "coverage_issue" not in rec


async def test_a_table_that_could_not_be_read_whole_says_so(monkeypatch):
    from app.agent import table_store

    monkeypatch.setattr(get_settings(), "table_max_rows", 2100)
    ctx, _, _ = await _sampled(monkeypatch)
    assert (await table_store.whole(ctx, ctx.results[-1])).truncated


async def test_a_script_gets_only_the_rows_asked_about(monkeypatch):
    from app.agent import table_store
    from app.jobs import builtin

    ctx, _, rid = await _sampled(monkeypatch)
    sent = {}

    async def invoke(spec, payload):
        sent.update(json.loads(payload), spec=spec)
        return {"stdout": "top SKU-1 52\n"}

    monkeypatch.setattr(builtin, "invoke", invoke)
    code = "from collections import Counter\nc = Counter()\nfor r in rows: c[r[3]] += r[4]\nprint('top', *c.most_common(1)[0])"
    out = await table_store.compute(ctx, code, [rid], {"1": "Online"})
    assert out["stdout"] == "top SKU-1 52\n" and out["rows_used"] == {rid: 1300}
    assert "import" not in sent["code"] and sent["spec"]["operation"] == "isolated_python"
    assert ctx.derived[-1]["data"]["lines"] == ["top SKU-1 52"]  # the reply may quote what it printed


async def test_scripts_cannot_import_or_guess(monkeypatch):
    from app.agent import table_store

    ctx, _, rid = await _sampled(monkeypatch)
    assert "error" in await table_store.compute(ctx, "import os\nprint(os.environ)", [rid])
    assert "error" in await table_store.compute(ctx, "print(rows)", ["r99"])
    none = await table_store.compute(ctx, "print(rows)", [rid], {"1": "Nowhere"})
    assert "does not prove zero" in none["next"] and none["sample_rows"]


@pytest.mark.parametrize("asked", [5, 5000])
@pytest.mark.parametrize("cap", [200_000, 40_000])
async def test_a_source_that_cuts_long_answers_is_read_in_smaller_pages(asked, cap):
    """Some sources end every answer at a fixed length: a 5,000-row page arrives as broken text, not as rows."""
    from app.agent import table_store, tables
    from app.connectors.mcp_client import result_payload

    total, calls = 6000, []

    def page(a):
        rows = [{"item": f"I{i}", "name": "Ward visit " + "x" * (i % 90), "place": f"P{i % 7}", "qty": 1}
                for i in range(a["offset"], min(total, a["offset"] + a["limit"]))]  # fmt: skip
        text = json.dumps({"totalRows": total, "returnedRows": len(rows), "offset": a["offset"], "limit": a["limit"],
                           "hasMore": a["offset"] + len(rows) < total, "data": rows}, indent=1)  # fmt: skip
        text = text if len(text) <= cap else text[:cap] + "\n... cut: narrow the filters"
        return result_payload({"content": [{"type": "text", "text": text}]})

    async def call(a):
        calls.append(a["limit"])
        return page(a)

    store = table_store.PagedRows()
    out = await tables.all_pages(page({"offset": 0, "limit": min(asked, 50)}), {"limit": asked}, call, store)
    assert not out.get("truncated") and len(store) == total
    assert [r["item"] for r in store] == [f"I{i}" for i in range(total)]  # every row once, in order
    assert len(calls) < 2 * total * 170 / cap + 12  # sized from what arrived, not found by trial and error


async def test_an_error_page_is_not_mistaken_for_a_cut_one():
    from app.agent import tables

    first = {"data": [{"a": 1}] * 5, "limit": 5, "offset": 0, "totalRows": 50, "hasMore": True}
    calls = []

    async def call(a):
        calls.append(a)
        return {"text": "Sorry, not available"}

    out = await tables.all_pages(first, {}, call)
    assert out["truncated"] and len(calls) == 2  # asked once more, then said plainly that it is not the whole table


async def test_a_first_page_that_arrives_broken_off_is_read_in_a_smaller_one(monkeypatch):
    from app.agent import table_store
    from app.connectors.mcp_client import result_payload

    ctx, calls, files = _setup(monkeypatch, total=6000, computer=False)

    async def invoke(db, user, conn, tool_name, args, attachments=None):
        calls.append(dict(args))
        text = json.dumps(_page(int(args.get("offset", 0)), int(args.get("limit", 500)), 6000), indent=1)
        text = text if len(text) <= 60_000 else text[:60_000] + "... cut"
        return result_payload({"content": [{"type": "text", "text": text}]})

    monkeypatch.setattr(deep, "invoke_named", invoke)
    out = await deep.call_user_tool(ctx, "gw", "srv__get_sku_daily", {"from_date": uuid.uuid4().hex, "limit": 5000})
    assert out["big_table"] and len(out["sample_rows"]) == 8 and [c["limit"] for c in calls] == [5000, 50]
    store = await table_store.whole(ctx, ctx.results[-1])
    assert len(store) == 6000 and not store.truncated


async def test_a_follow_up_uses_the_table_already_read_and_other_people_never_do(monkeypatch):
    from app.agent import coverage, table_store

    monkeypatch.setattr(table_store, "_kept", table_store.collections.OrderedDict())
    args = {"from_date": uuid.uuid4().hex}

    async def turn(user):
        ctx, calls, files = _setup(monkeypatch, total=6000, computer=False)
        ctx.user = SimpleNamespace(id=user, timezone="UTC")
        ctx.routing["analysis"] = SimpleNamespace(operation="group", start=None, end=None)
        await deep.call_user_tool(ctx, "gw", "srv__get_sku_daily", dict(args), requested_metric="units")
        assert coverage.unresolved(ctx)  # so far only a sample
        store = await table_store.whole(ctx, ctx.results[-1])
        assert len(store) == 6000 and not coverage.unresolved(ctx)
        return len(calls)

    monkeypatch.setattr(coverage.arg_repair, "echoes", lambda data: {})
    first = await turn("a")
    assert first > 2 and await turn("a") <= 1 and await turn("b") >= first - 1


async def test_a_table_goes_to_the_computer_only_when_something_there_is_needed(monkeypatch):
    ctx, calls, files = _setup(monkeypatch, total=6000)
    tool = next(t for t in deep.harness_tools(ctx) if t.name == "table_to_computer")
    out = json.loads(await tool.coroutine(connector_slug="gw", tool_name="srv__get_sku_daily", args={"from_date": uuid.uuid4().hex}))
    assert out["big_table"] and not files
    out = json.loads(await tool.coroutine(connector_slug="gw", tool_name="srv__get_sku_daily", args={"from_date": uuid.uuid4().hex}, needs="a chart"))
    assert out["saved_to_computer"] and files


def _cut(value, size):
    from app.connectors.mcp_client import result_payload

    return result_payload({"content": [{"type": "text", "text": json.dumps(value, indent=1)[:size] + "... cut"}]})


async def test_a_paged_table_cut_without_a_limit_being_sent_is_asked_for_in_smaller_pages(monkeypatch):
    ctx, calls, files = _setup(monkeypatch, total=6000, computer=False)
    ctx.routing["analysis"] = SimpleNamespace(operation="group", start=None, end=None)

    async def invoke(db, user, conn, tool_name, args, attachments=None):
        calls.append(dict(args))
        inner = args["arguments"]
        return _cut(_page(int(inner.get("offset", 0)), int(inner.get("limit", 5000)), 6000), 150_000) if inner.get("limit", 5000) > 500 else _page(
            int(inner.get("offset", 0)), int(inner["limit"]), 6000)

    monkeypatch.setattr(deep, "invoke_named", invoke)
    first = _cut(_page(0, 5000, 6000), 150_000)
    out = await deep._uncut_first_page(ctx, ctx.connectors["gw"], "gateway__execute", {"tool_name": "x", "arguments": {"day": "1"}}, first, None)
    assert out["totalRows"] == 6000 and len(out["data"]) == 50 and calls[-1]["arguments"] == {"day": "1", "limit": 50}


async def test_a_cut_list_that_cannot_be_paged_keeps_the_rows_that_arrived(monkeypatch):
    from app.agent import coverage, tables

    wards = {"ok": True, "wards": [{"name": f"W{i}", "visits": 900 - i} for i in range(300)], "count": 300, "by_city": []}
    ctx, calls, files = _setup(monkeypatch, total=0, computer=False)
    out = await deep._uncut_first_page(ctx, ctx.connectors["gw"], "x", {}, _cut(wards, 6000), None)
    assert not calls and out["wards"][0] == {"name": "W0", "visits": 900} and 50 < out["complete_rows"] == len(out["wards"]) < 300
    assert coverage.incomplete(out) and "later rows are missing" in out["note"]
    assert tables.salvage(_cut([{"a": i} for i in range(100)], 300))["rows"][0] == {"a": 0}
    assert tables.salvage({"text": "Service unavailable"}) is None and tables.salvage({"text": '{"error": "nope'}) is None


async def test_a_shortened_preview_of_a_complete_answer_is_not_called_partial(monkeypatch):
    from app.agent import analysis_plan

    ctx, calls, files = _setup(monkeypatch, total=0, computer=False)
    ctx.routing["analysis"] = analysis_plan.Intent(operation="group")

    async def invoke(db, user, conn, tool_name, args, attachments=None):
        return {"ok": True, "wards": [{"name": f"Ward {i}", "note": "x" * 90, "visits": 900 - i} for i in range(300)], "count": 300}

    monkeypatch.setattr(deep, "invoke_named", invoke)
    shown = (await deep.call_user_tool(ctx, "gw", "srv__get_sku_daily", {"from_date": uuid.uuid4().hex}))["source_data"]
    assert "partial" not in shown and "nothing is missing" in shown["preview"] and shown["left_out_items"]
