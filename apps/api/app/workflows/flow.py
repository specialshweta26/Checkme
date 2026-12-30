"""Free-form workflows (docs/AGENT_BUILDER.md "Connections"): each step says what it runs after, and the run follows
those connections.

A step's ``after`` is a list of ``{"from": <step id> | "trigger", "port": <branch>}``. ``port`` is only for the two
steps that branch: ``if`` (yes, no) and ``switch`` (one of its cases). A step runs once every connection into it is
settled and at least one of them was taken. Steps that don't wait for each other run at the same time.
"""

from __future__ import annotations

import asyncio
from typing import Any

MODE = "flow"
TRIGGER = "trigger"
BRANCHING = ("if", "switch")
MAX_CASES = 8
MAX_AT_ONCE = 6


def ports(step: dict) -> list[str]:
    if step.get("type") == "if":
        return ["yes", "no"]
    if step.get("type") == "switch":
        return [c["id"] for c in (step.get("config") or {}).get("cases") or []]
    return []


# ---------------------------------------------------------------- checking and storing connections


def _entry(raw: Any) -> tuple[str, str]:
    if isinstance(raw, dict):
        return str(raw.get("from") or "").strip(), str(raw.get("port") or "").strip()
    return str(raw or "").strip(), ""


def link(steps: list[dict], raw_steps: list) -> None:
    """Set every step's ``after`` from what was sent. A step sent without ``after`` follows the one before it, so a
    plain list of steps is a chain; an empty list leaves it unconnected. Raises ValueError with a message to show."""
    ids: dict[str, dict] = {}
    for i, (step, raw) in enumerate(zip(steps, raw_steps)):
        ids.setdefault(str(raw.get("id") or f"s{i + 1}"), step)
    for step in steps:  # what the builder calls it now, then its name (a model writes names)
        ids.setdefault(step["id"], step)
    for step in steps:
        ids.setdefault(step["name"].lower(), step)
    for i, (step, raw) in enumerate(zip(steps, raw_steps)):
        sent = raw.get("after")
        if sent is None:
            sent = [_follow(steps[i - 1])] if i else [TRIGGER]
        out: list[dict] = []
        for item in sent if isinstance(sent, list) else [sent]:
            ref, port = _entry(item)
            if not ref:
                continue
            if ref == TRIGGER:
                edge = {"from": TRIGGER}
            else:
                src = ids.get(ref) or ids.get(ref.lower())
                if src is None:
                    raise ValueError(f'"{step["name"]}" is connected to a step that isn\'t there ({ref[:40]}).')
                edge = {"from": src["id"]}
                if src.get("type") in BRANCHING:
                    edge["port"] = _port(src, port)
            if edge not in out:
                out.append(edge)
        step["after"] = out
    loop = find_loop(steps)
    if loop:
        raise ValueError(f"These connections go round in a loop: {' → '.join(loop)}. Remove one of them. To repeat a step, use Run once per item.")


def _follow(step: dict) -> dict:
    found = ports(step)
    return {"from": step["id"], "port": found[0]} if found else {"from": step["id"]}


def _port(src: dict, port: str) -> str:
    known = ports(src)
    if port in known:
        return port
    names = {c["name"].lower(): c["id"] for c in (src.get("config") or {}).get("cases") or []}
    found = names.get(port.lower()) or (port.lower() if port.lower() in known else "")
    if not found:
        raise ValueError(f'Choose which path out of "{src["name"]}" to connect.')
    return found


def find_loop(steps: list[dict]) -> list[str]:
    """The names of the steps in a loop, or []."""
    by = {s["id"]: s for s in steps}
    state: dict[str, int] = {}
    trail: list[str] = []

    def visit(sid: str) -> list[str]:
        state[sid] = 1
        trail.append(sid)
        for e in by[sid].get("after") or []:
            src = e["from"]
            if src not in by:
                continue
            if state.get(src) == 1:
                return [by[x]["name"] for x in reversed(trail[trail.index(src):])] + [by[sid]["name"]]
            if src not in state and (found := visit(src)):
                return found
        trail.pop()
        state[sid] = 2
        return []

    for s in steps:
        if s["id"] not in state and (found := visit(s["id"])):
            return found
    return []


def ancestors(steps: list[dict], sid: str) -> set[str]:
    by = {s["id"]: s for s in steps}
    out: set[str] = set()
    todo = [sid]
    while todo:
        for e in by[todo.pop()].get("after") or []:
            if e["from"] in by and e["from"] not in out:
                out.add(e["from"])
                todo.append(e["from"])
    return out


def read_as_data(steps: list[dict], sid: str) -> bool:
    """Does a step right after this one take its output apart, rather than hand it to an agent?"""
    for s in steps:
        if not any(e["from"] == sid for e in s.get("after") or []):
            continue
        kind = s.get("type") or "agent"
        check = (s.get("config") or {}).get("condition") if kind == "if" else s.get("condition")
        if (check or {}).get("type") == "field" or s.get("for_each") or kind not in ("agent", *BRANCHING):
            return True
        if kind in BRANCHING and read_as_data(steps, s["id"]):
            return True
    return False


# ---------------------------------------------------------------- running


async def run(*, name: str, steps: list[dict], recs: list[dict], run_input: str, run_one, gate, decide, changed, untrusted: bool) -> dict:
    """Run the steps along their connections. Everything is worked out from the step records, so a run picked up again
    after a restart or an approval carries on where it was."""
    from app.workflows import engine

    spec_of = {s["id"]: s for s in steps}
    rec_of = {r["id"]: r for r in recs}
    for r in recs:
        goes_on = r["status"] == "failed" and (spec_of[r["id"]].get("on_error") == "continue" or r.get("approved_at"))
        if r["status"] not in ("succeeded", "skipped", "needs_approval") and not goes_on:
            r["status"] = "pending"  # cut off by a restart

    def state(edge: dict) -> str:
        if edge["from"] == TRIGGER:
            return "taken"
        src = rec_of[edge["from"]]
        st = src["status"]
        if st == "succeeded" and src.get("split") is not None:
            return "taken" if src["split"].get(edge.get("port")) else "not_taken"  # each row went its own way
        if st == "succeeded":
            return "taken" if src.get("port") is None or src["port"] == edge.get("port") else "not_taken"
        if st == "skipped":
            return "not_taken" if src.get("unreached") else "taken"
        if st == "failed":
            return "taken" if spec_of[src["id"]].get("on_error") == "continue" else "not_taken"
        return "waiting"

    def inputs(sid: str) -> list[dict]:
        """The outputs that reach a step. A decision, and a step its own condition skipped, pass on what they got."""
        out: list[dict] = []
        for e in spec_of[sid].get("after") or []:
            if e["from"] == TRIGGER or state(e) != "taken":
                continue
            src = rec_of[e["from"]]
            if src["status"] == "succeeded" and src.get("split") is not None:
                found = [_side(src, e.get("port") or "")]
            elif src["status"] == "skipped" or spec_of[src["id"]].get("type") in BRANCHING:
                found = inputs(src["id"])
            elif src["status"] == "failed":
                found = [{**src, "output": f"(this step failed: {src.get('error') or 'no reason given'})", "data": None}]
            else:
                found = [src]
            out += [f for f in found if all(f["id"] != o["id"] for o in out)]
        return out

    def joined(found: list[dict]) -> dict | None:
        """What a condition, a loop or a block reads as "the previous step"."""
        if len(found) < 2:
            return found[0] if found else None
        from app.workflows import blocks

        value = blocks.merge({"how": "concat"}, {r["id"]: r for r in found}, [r["id"] for r in found])
        res = blocks._out(value)
        return {"id": "", "name": "The connected steps", "status": "succeeded", "output": res["text"], "data": res.get("data")}

    async def do(spec: dict, rec: dict, number: int) -> bool:
        found = inputs(spec["id"])
        if len(found) > 1 and all(f["status"] == "failed" for f in found):
            rec.update(status="failed", error="Every step connected to it failed.")
            await changed()
            return False
        prev = joined(found)
        if not await gate(spec, rec, prev):
            return True
        if spec.get("type") in BRANCHING:
            await _decide(engine, name, spec, rec, prev, run_input, decide, changed)
            return rec["status"] != "failed"
        above = ancestors(steps, spec["id"])
        return await run_one(number, spec, rec, f"step {number + 1} of {len(steps)}", prev, untrusted or bool(found),
                             before=[r for r in recs if r["id"] in above], inputs=found,
                             for_people=not read_as_data(steps, spec["id"]))  # fmt: skip

    running: dict[asyncio.Task, str] = {}
    def stopped() -> str:
        """The step whose failure ends the run, if any."""
        return next((r["id"] for r in recs if r["status"] == "failed" and spec_of[r["id"]].get("on_error") != "continue"), "")

    broke = stopped()
    try:
        while True:
            busy = set(running.values())
            moved = not broke
            while moved:  # a path that wasn't taken ends the steps along it
                moved = False
                for s in steps:
                    rec = rec_of[s["id"]]
                    if rec["status"] != "pending" or s["id"] in busy:
                        continue
                    states = [state(e) for e in leads(steps, s)]
                    if all(x == "not_taken" for x in states):
                        rec.update(status="skipped", unreached=True,
                                   skip_reason="The run took another path." if states else "Nothing is connected to it.")  # fmt: skip
                        moved = True
            if not broke:
                for i, s in enumerate(steps):
                    if len(running) >= MAX_AT_ONCE:
                        break
                    rec = rec_of[s["id"]]
                    if rec["status"] == "pending" and s["id"] not in busy and all(state(e) != "waiting" for e in s.get("after") or []):
                        running[asyncio.ensure_future(do(s, rec, i))] = s["id"]
                        busy.add(s["id"])
            if not running:
                break
            done, _ = await asyncio.wait(running, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                running.pop(task)
                task.result()  # raises what stopped the whole run, such as another process taking it over
            broke = stopped()
    finally:
        for task in running:
            task.cancel()
    if broke:
        for r in recs:
            if r["status"] == "pending":
                r["status"] = "skipped"
        await changed()
        bad = rec_of[broke]
        return {"status": "failed", "output": "", "error": f'Step "{bad["name"]}" failed: {bad.get("error") or ""}', "steps": recs}
    await changed()
    if any(r["status"] == "needs_approval" for r in recs):
        return engine._park(recs)
    if all(r.get("unreached") for r in recs):
        return {"status": "failed", "output": "", "error": "Nothing is connected to the start, so no step ran. Connect the first step to it.", "steps": recs}
    return engine._finish(recs, _output(steps, rec_of, inputs, state))


def _output(steps: list[dict], rec_of: dict, inputs, state) -> str:
    """The run's result: what the last step on each path produced."""
    ran = [s for s in steps if not rec_of[s["id"]].get("unreached")]
    ends = [s for s in ran if not any(e["from"] == s["id"] and state(e) == "taken" for t in ran for e in t.get("after") or [])]
    found: list[dict] = []
    for s in ends:
        rec = rec_of[s["id"]]
        if rec.get("split") is not None and rec["status"] == "succeeded":
            got = [_side(rec, p) for p in ("yes", "no") if rec["split"].get(p)] or [{**rec, "output": "There was nothing to handle this time."}]
        elif rec["status"] == "skipped" or s.get("type") in BRANCHING:
            got = inputs(s["id"])
        elif rec["status"] == "failed":
            got = [{**rec, "output": f"(this step failed: {rec.get('error') or 'no reason given'})"}]
        else:
            got = [rec]
        found += [g for g in got if all(g["id"] != f["id"] for f in found)]
    if not found:
        return "Every step was skipped." if all(rec_of[s["id"]]["status"] == "skipped" for s in ran) else "No step made a result on the path this run took."
    if len(found) == 1:
        return found[0].get("output") or ""
    return "\n\n".join(f"## {f['name']}\n\n{f.get('output') or ''}" for f in found)


def _side(rec: dict, port: str) -> dict:
    """The rows an If sent one way, as a step's output."""
    from app.workflows import blocks

    rows = (rec.get("split") or {}).get(port) or []
    res = blocks._out(rows)
    return {"id": f"{rec['id']}:{port}", "name": f"{rec.get('name')} ({port.capitalize()})", "status": "succeeded", "output": res["text"], "data": rows}


def leads(steps: list[dict], step: dict) -> list[dict]:
    """The connections that decide whether a step runs. One on a path of a decision that is also connected to
    something before that decision only reads it: the path decides."""
    after = step.get("after") or []
    above: set[str] = set()
    for e in after:
        if e.get("port"):
            above |= {TRIGGER, *ancestors(steps, e["from"])}
    return [e for e in after if e.get("port") or e["from"] not in above]


def clashing_ends(steps: list[dict]) -> tuple[dict, dict] | None:
    """Two last steps made for opposite paths of one decision that both run whichever way it goes, or None. Each also
    waits for something that always runs, and a step that waits for several runs when any of them did."""
    by = {s["id"]: s for s in steps}
    read = {e["from"] for s in steps for e in s.get("after") or []}
    ends = [s for s in steps if s["id"] not in read]
    for q in (s for s in steps if s.get("type") in BRANCHING and not (s.get("config") or {}).get("each")):
        ran: dict[str, set[str]] = {}
        for port in ports(q):
            on: set[str] = {TRIGGER}
            for _ in steps:  # settled after at most one round per step
                on |= {s["id"] for s in steps if any(e["from"] in on and (e["from"] != q["id"] or e.get("port") == port) for e in leads(steps, s))}
            ran[port] = on
        always = set.intersection(*ran.values()) if ran else set()
        made_for = {}
        for s in ends:
            above = {a for a in ancestors(steps, s["id"]) if a in by}
            made_for[s["id"]] = {p for p in ran if above & (ran[p] - always)}
        both = [s for s in ends if s["id"] in always and len(made_for[s["id"]]) == 1]
        for i, a in enumerate(both):
            for b in both[i + 1 :]:
                if made_for[a["id"]] != made_for[b["id"]]:
                    return a, b
    return None


async def _decide(engine, name: str, spec: dict, rec: dict, prev: dict | None, run_input: str, decide, changed) -> None:
    """An if or a switch: record which way the run goes."""
    import time

    cfg = spec.get("config") or {}
    rec.update(status="running", started_at=engine._now())
    await changed()
    t0 = time.monotonic()
    text = engine.passed_on(prev) if prev else run_input
    if spec["type"] == "if" and cfg.get("each"):
        from app.workflows import blocks

        try:
            rows = blocks.rows_of(blocks.value_of(prev) if prev else blocks.input_value(run_input), cfg.get("path") or "", what="This If")
            yes, no = await blocks.keep(rows, cfg.get("condition"))
        except (blocks.BlockError, ValueError) as exc:
            rec.update(status="failed", error=str(exc)[:800], finished_at=engine._now())
            await changed()
            return
        rec.update(status="succeeded", split={"yes": yes, "no": no}, output=f"{len(yes)} yes, {len(no)} no", finished_at=engine._now(),
                   duration_ms=int((time.monotonic() - t0) * 1000))  # fmt: skip
        await changed()
        return
    if spec["type"] == "if":
        ok, why = await engine.condition_holds(cfg.get("condition") or {}, text, prev.get("data") if prev else None, decide)
        port, label = ("yes", "Yes") if ok else ("no", "No")
    else:
        cases = cfg.get("cases") or []
        options = [{"id": c["id"], "name": c["name"], "instruction": c.get("when") or ""} for c in cases]
        lead = {"instruction": cfg.get("instruction") or "Pick the path that fits the input best."}
        ask = engine.router_messages(name, lead, options, text)
        typed = getattr(decide, "typed", None)

        async def pick(messages):
            return await typed("route", {"workflow": name, "instructions": lead["instruction"], "request": text}, engine._options(options), messages)

        choice, err = await engine._ask(pick if typed else decide, ask)
        said = str(choice.get("step") or "").strip()
        hit = next((c for c in cases if said and said.lower() in (c["id"].lower(), c["name"].lower())), None)
        why = str(choice.get("reason") or "").strip()[:500]
        if hit is None:
            hit, why = cases[0], f"Used the first path because the choice couldn't be made ({err or 'the answer named no path'})."
        port, label = hit["id"], hit["name"]
    rec.update(status="succeeded", port=port, decision={"step": port, "reason": why}, output=f"{label}: {why}" if why else label,
               finished_at=engine._now(), duration_ms=int((time.monotonic() - t0) * 1000))  # fmt: skip
    await changed()


def describe(steps: list[dict]) -> list[str]:
    """What each step runs after, in words, for cards and summaries."""
    by = {s["id"]: s for s in steps}

    def one(e: dict) -> str:
        if e["from"] == TRIGGER:
            return "the start"
        src = by.get(e["from"]) or {}
        if not e.get("port"):
            return src.get("name") or e["from"]
        case = next((c["name"] for c in (src.get("config") or {}).get("cases") or [] if c["id"] == e["port"]), e["port"].capitalize())
        return f"{src.get('name')} ({case})"

    return [", ".join(one(e) for e in s.get("after") or []) or "nothing yet" for s in steps]

