from types import SimpleNamespace
from app.agent.profiling import profile, attach
from app.agent.deep import inspect_user_result


def test_profile():
    rows = [dict(itemId=i, amount=i, rate=i, day=f"2026-12-0{i}", label=None) for i in range(1, 4)]
    p = profile(rows)
    c = p["columns"]
    assert c["amount"]["mean"] == 2 and c["amount"]["min"] == 1 and c["amount"]["max"] == 3
    assert c["amount"]["summation"].startswith("possibly") and c["rate"]["summation"] == "non-additive"
    assert c["itemId"]["possible_key"] and c["label"]["missing"] == 3
    assert c["day"]["latest_observed"] == "2026-12-03"
    q = profile({"data": rows + rows, "hasMore": True}, [dict(result_id="r1", profile=p)])
    assert q["duplicate_rows"] == 3 and q["partial"] and q["columns"]["itemId"]["possible_join"] == "r1"


def test_limits():
    p = profile({"columns": ["unit"], "rows": [[1]] * 501})
    assert p["examined"] == 500 and p["partial"] and p["columns"]["0:unit"]["distinct"] == 1
    assert not profile({"x": "x" * 1600000})
    assert not profile({"errors": ["bad"]})


def test_retrieval():
    rows = [{"id": 1}, {"id": 2}]
    ctx = SimpleNamespace(results=[dict(result_id="r1", data=rows), dict(result_id="r2", data=[])], routing={})
    out = attach(ctx, rows, {"data": rows}, "r1")
    assert out["data_profile"] == inspect_user_result(ctx, "r1", "$profile")["profile"]
    assert "profile" not in ctx.results[-1] and ctx.routing["plan"]["profiles"] == 1
