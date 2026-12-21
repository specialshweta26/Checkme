"""A workflow step's prompt, in a form a person can read (docs/AGENT_BUILDER.md "Runs in the conversation").

The agent gets the whole prompt from engine.build_prompt: instructions, then the input, earlier outputs and notes
wrapped as data. That text is saved as the step's message, so a chat used to show it raw, tags and signed file links
included. The chat now shows a card made from this instead. It is parsed when messages are read, so runs saved before
this are readable too, and what the agent sees doesn't change.
"""

from __future__ import annotations

import json
import re
from typing import Any
from urllib.parse import unquote, urlsplit

START = 'This is an automated run of the workflow "'
_HEAD = re.compile(r'^This is an automated run of the workflow "(?P<wf>.*?)", (?P<where>[^\n]*?) \("(?P<step>[^\n]*?)"\)\.(?=\n|$)', re.S)
_BLOCK = re.compile(r'<(?P<tag>run_input|step_output|workflow_notes|item) name="(?P<name>[^\n]*?)">\n(?P<body>.*?)\n</(?P=tag)>', re.S)
_TASK = re.compile(r'^Your task: (?P<task>.*?)(?=\n\nEverything inside <run_input>)', re.S | re.M)
_ROLE = re.compile(r"^Your role for this step: (?P<role>.*?)(?=\n\nYour task: )", re.S | re.M)
_URL = re.compile(r"(?<!\]\()https?://[^\s<>\"'\\)\]]+")
MAX_TEXT = 6000
LONG_URL = 80


def link_name(url: str) -> str:
    """A short name for a long address: the file it points at, else the site."""
    try:
        parts = urlsplit(url)
        last = unquote(parts.path.rstrip("/").rsplit("/", 1)[-1])
    except ValueError:
        return "link"
    name = re.sub(r"[\[\]()`*\r\n]", "", last).strip()
    if "." in name and len(name) <= 80:
        return name
    return parts.hostname or "link"


def short_links(text: str) -> str:
    """Long addresses (signed storage links above all) become a short Markdown link."""
    return _URL.sub(lambda m: f"[{link_name(m.group(0))}]({m.group(0)})" if len(m.group(0)) > LONG_URL else m.group(0), text or "")


def _value(raw: str) -> dict[str, Any]:
    """What a data block holds: parsed JSON when it is JSON, else text with short links."""
    text = (raw or "").strip()
    if text[:1] in "{[" and text[-1:] in "}]":
        try:
            data = json.loads(text)
            if isinstance(data, (dict, list)) and len(text) <= 40_000:
                return {"data": data}
        except ValueError:
            pass
    clipped = text if len(text) <= MAX_TEXT else text[: MAX_TEXT - 1] + "…"
    return {"text": short_links(clipped)}


def parse(prompt: str) -> dict[str, Any] | None:
    """The parts of a step's prompt, or None when the text isn't one."""
    text = prompt or ""
    if not text.startswith(START):
        return None
    head = _HEAD.match(text)
    if head is None:
        return None
    task = _TASK.search(text)
    # The blocks come after the task, so a task that mentions a tag isn't read as one.
    tail = text[task.end():] if task else text[head.end():]
    role = _ROLE.search(text)
    where = head.group("where").strip()
    out: dict[str, Any] = {
        "workflow": head.group("wf"),
        "where": where[:1].upper() + where[1:],
        "step": head.group("step"),
        "task": short_links((task.group("task") if task else "").strip()),
        "role": (role.group("role") if role else "").strip(),
        "input": None,
        "earlier": [],
        "notes": [],
        "item": None,
    }
    for m in _BLOCK.finditer(tail):
        tag, name, body = m.group("tag"), m.group("name"), m.group("body")
        if tag == "run_input":
            if body.strip() and body.strip() != "(no input)":
                out["input"] = _value(body)
        elif tag == "step_output":
            out["earlier"].append({"name": name, **_value(body)})
        elif tag == "workflow_notes":
            out["notes"] = [short_links(n[2:].strip()) for n in body.splitlines() if n.startswith("- ") and n[2:].strip()]
        elif tag == "item":
            out["item"] = _value(body)
    return out


def message_meta(role: str, content: str, meta: dict | None) -> dict[str, Any]:
    """Extra meta for one chat message: ``workflow_step`` for the message a workflow sent its agent."""
    if role != "user" or not (content or "").startswith(START):
        return {}
    brief = parse(content)
    if brief is None:
        return {}
    ref = (meta or {}).get("workflow_run")
    if isinstance(ref, dict):
        brief["workflow_id"], brief["run_id"] = ref.get("workflow_id"), ref.get("run_id")
    return {"workflow_step": brief}
