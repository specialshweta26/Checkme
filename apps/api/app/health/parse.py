"""What a phone sends, read into samples (docs/HEALTH.md "What can be sent").

Three shapes, so a user can link with whatever their phone has:
- Health Auto Export's JSON: {"data": {"metrics": [{name, units, data: [...]}], "workouts": [...]}}
- a list: {"samples": [{metric, value, unit, at, source}]}
- plain names and numbers, which Apple's Shortcuts makes easily: {"steps": 8123, "weight": "80.2 kg"}

No list of known metrics: whatever the phone calls a measure is kept under that name, and the model reads names by meaning.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone, tzinfo
from typing import Any, Iterator

MAX_SAMPLES = 20000
MAX_NAME = 80
WORKOUT = "workout"
ABOUT = {"date", "at", "day", "source", "device", "timezone"}  # says something about a plain message, isn't a measure
_NUMBER = re.compile(r"^\s*(-?\d[\d,\u202f\u00a0]*(?:\.\d+)?)\s*(.*)$", re.S)


class HealthError(ValueError):
    """What was sent can't be read; the message is for the person setting it up."""


@dataclass
class Sample:
    metric: str
    at: datetime
    day: date  # the day on the phone, whatever zone the server is in
    value: float | None
    unit: str = ""
    source: str = ""
    data: dict = field(default_factory=dict)
    key: str = ""  # the phone's own id, when it has one

    @property
    def ref(self) -> str:
        """Sending the same thing again updates it instead of counting it twice."""
        text = self.key or f"{self.source}|{self.at.astimezone(timezone.utc).isoformat()}"
        return hashlib.sha256(f"{self.metric}|{text}".encode()).hexdigest()


def number(value: Any) -> tuple[float | None, str]:
    """8123, "8,123 steps" or "80.2 kg" as a number and a unit."""
    if isinstance(value, bool) or value is None:
        return None, ""
    if isinstance(value, (int, float)):
        out, unit = float(value), ""
    else:
        found = _NUMBER.match(str(value))
        if not found:
            return None, ""
        out, unit = float(re.sub(r"[,\u202f\u00a0]", "", found[1])), found[2].strip()
    return (out, unit[:40]) if abs(out) < 1e12 else (None, "")


def moment(value: Any, tz: tzinfo, default: datetime | None = None) -> datetime:
    """"2026-12-28 07:30:00 +0530", ISO, or a bare day; local to the user when it has no offset."""
    text = str(value or "").strip()
    if not text:
        if default is None:
            raise HealthError("A sample has no date.")
        return default
    fixed = re.sub(r"\s+([+-]\d{2}):?(\d{2})$", r"\1:\2", text.replace("Z", "+00:00"))
    try:
        at = datetime.fromisoformat(fixed)
    except ValueError as exc:
        raise HealthError(f"Can't read the date {text[:40]!r}. Send it like 2026-12-28T07:30:00+05:30.") from exc
    return at if at.tzinfo else at.replace(tzinfo=tz)


def _name(value: Any) -> str:
    return re.sub(r"[\s_]+", " ", str(value or "")).strip().lower()[:MAX_NAME]


def _source(value: Any) -> str:
    return str((value.get("name") if isinstance(value, dict) else value) or "").strip()[:120]


def _numbers(point: dict) -> dict:
    """The point's other figures (sleep stages, systolic and diastolic, a workout's distance)."""
    out: dict[str, Any] = {}
    for key, value in point.items():
        if isinstance(value, dict) and "qty" in value:
            amount, _ = number(value.get("qty"))
            if amount is not None:
                out[str(key)[:40]] = f"{amount:g} {str(value.get('units') or '')[:20]}".strip()
        elif isinstance(value, (int, float)) and not isinstance(value, bool):
            out[str(key)[:40]] = value
        elif isinstance(value, str) and key not in {"source", "id"} and len(value) <= 120:
            out[str(key)[:40]] = value
        if len(out) >= 24:
            break
    return out


def _metric(block: dict, tz: tzinfo) -> Iterator[Sample]:
    name, unit = _name(block.get("name")), str(block.get("units") or "")[:40]
    for point in block.get("data") or []:
        if not name or not isinstance(point, dict):
            continue
        at = moment(point.get("date") or point.get("start"), tz)
        value = next((v for k in ("qty", "Avg", "avg", "totalSleep", "value") if (v := number(point.get(k))[0]) is not None), None)
        extra = {k: v for k, v in _numbers(point).items() if k not in {"date", "qty"}}
        label = point.get("value")
        # A point that names its kind ("Deep", "In Bed") is its own measure: adding them up would count a night twice.
        kind = f"{name} ({_name(label)})"[:MAX_NAME] if isinstance(label, str) and label.strip() and number(label)[0] is None else name
        if value is None and not extra:
            continue
        yield Sample(kind, at, at.date(), value, unit, _source(point.get("source")), extra)


def _workout(row: dict, tz: tzinfo) -> Sample | None:
    if not isinstance(row, dict) or not row.get("start"):
        return None
    start = moment(row["start"], tz)
    seconds = number(row.get("duration"))[0]
    if seconds is None and row.get("end"):
        seconds = (moment(row["end"], tz) - start).total_seconds()
    extra = {k: v for k, v in _numbers(row).items() if k not in {"duration", "start"}}
    return Sample(WORKOUT, start, start.date(), round(seconds / 60, 1) if seconds is not None else None, "min",
                  _source(row.get("source")), extra, key=str(row.get("id") or "")[:100])  # fmt: skip


def _plain(body: dict, tz: tzinfo, now: datetime) -> Iterator[Sample]:
    """Names and numbers for one day. Sent again later that day, the new number replaces the old one."""
    local = now.astimezone(tz)
    at = moment(body.get("date") or body.get("at") or body.get("day"), tz, local.replace(hour=0, minute=0, second=0, microsecond=0))
    at = at.replace(hour=0, minute=0, second=0, microsecond=0)
    source = _source(body.get("source") or body.get("device"))
    for key, raw in body.items():
        if str(key).lower() in ABOUT:
            continue
        value, unit = number(raw)
        if value is not None and _name(key):
            yield Sample(_name(key), at, at.date(), value, unit, source)


def read(body: Any, tz: tzinfo, now: datetime) -> list[Sample]:
    """Every sample in a message. Raises HealthError with what to change when there is nothing usable in it."""
    if isinstance(body, str):  # a shortcut can send its dictionary as text
        try:
            body = json.loads(body)
        except ValueError as exc:
            raise HealthError("Send JSON.") from exc
    if isinstance(body, list):
        body = {"samples": body}
    if not isinstance(body, dict):
        raise HealthError("Send a JSON object.")
    data = body.get("data") if isinstance(body.get("data"), dict) else body
    out: list[Sample] = []
    if isinstance(data.get("metrics"), list) or isinstance(data.get("workouts"), list):
        for block in data.get("metrics") or []:
            if isinstance(block, dict):
                out.extend(_metric(block, tz))
        out.extend(s for row in data.get("workouts") or [] if (s := _workout(row, tz)))
    elif isinstance(data.get("samples"), list):
        for row in data["samples"]:
            if not isinstance(row, dict):
                continue
            value, unit = number(row.get("value") if row.get("value") is not None else row.get("qty"))
            name = _name(row.get("metric") or row.get("name") or row.get("type"))
            if name and value is not None:
                at = moment(row.get("at") or row.get("date") or row.get("start"), tz, now.astimezone(tz))
                out.append(Sample(name, at, at.date(), value, str(row.get("unit") or row.get("units") or unit)[:40], _source(row.get("source"))))
    else:
        out.extend(_plain(data.get("metrics") if isinstance(data.get("metrics"), dict) else data, tz, now))
    latest = now + timedelta(days=2)
    kept = {s.ref: s for s in out if s.at <= latest}
    if len(kept) > MAX_SAMPLES:
        raise HealthError(f"That is more than {MAX_SAMPLES} readings at once. Send daily totals, or fewer days at a time.")
    return list(kept.values())
