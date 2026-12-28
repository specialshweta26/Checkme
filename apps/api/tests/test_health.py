"""Reading what a phone sends (app/health/parse.py), and the link, storage and agent tool against a database."""

from __future__ import annotations

import json
import os
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from app.health.parse import HealthError, read
from tests.test_user_memory_db import factory  # noqa: F401 - the fixture is used by name

IST = ZoneInfo("Asia/Kolkata")
NOW = datetime(2026, 12, 28, 6, 0, tzinfo=timezone.utc)


def test_health_auto_export_metrics_sleep_pressure_and_workouts():
    body = {"data": {"metrics": [
        {"name": "step_count", "units": "count", "data": [{"qty": 8500, "date": "2026-12-27 00:00:00 +0530", "source": "Watch"}]},
        {"name": "heart_rate", "units": "count/min", "data": [{"date": "2026-12-27 07:00:00 +0530", "Min": 60, "Avg": 72, "Max": 90}]},
        {"name": "sleep_analysis", "units": "hr", "data": [{"date": "2026-12-27 00:00:00 +0530", "totalSleep": 7.5, "deep": 1.5},
                                                           {"date": "2026-12-26 23:00:00 +0530", "qty": 0.5, "value": "Deep"}]},
        {"name": "blood_pressure", "units": "mmHg", "data": [{"date": "2026-12-27 08:00:00 +0530", "systolic": 120, "diastolic": 80}]},
    ], "workouts": [{"id": "w1", "name": "Running", "start": "2026-12-27 07:00:00 +0530", "end": "2026-12-27 07:30:00 +0530",
                     "duration": 1800, "distance": {"qty": 4.2, "units": "km"}}]}}  # fmt: skip
    got = {s.metric: s for s in read(body, IST, NOW)}
    assert got["step count"].value == 8500 and got["step count"].day.isoformat() == "2026-12-27"  # the phone's day, not UTC's
    assert got["heart rate"].value == 72 and got["heart rate"].data["Max"] == 90
    assert got["sleep analysis"].value == 7.5 and got["sleep analysis (deep)"].value == 0.5
    assert got["blood pressure"].value is None and got["blood pressure"].data == {"systolic": 120, "diastolic": 80}
    assert got["workout"].value == 30 and got["workout"].data["distance"] == "4.2 km" and got["workout"].data["name"] == "Running"


def test_plain_numbers_as_a_shortcut_sends_them():
    got = {s.metric: s for s in read({"Steps": "8,123 count", "weight": "80.2 kg", "note": "hi", "source": "iPhone"}, IST, NOW)}
    assert (got["steps"].value, got["weight"].value, got["weight"].unit) == (8123, 80.2, "kg") and "note" not in got
    later = read({"Steps": 9000, "source": "iPhone"}, IST, NOW + timedelta(hours=3))[0]
    assert later.ref == got["steps"].ref  # the same day again: replaced, not added
    assert read([{"metric": "Weight", "value": 80, "unit": "kg", "at": "2026-12-28T07:00"}], IST, NOW)[0].at.utcoffset() == timedelta(hours=5.5)
    assert read(json.dumps({"steps": 1}), IST, NOW)[0].value == 1


@pytest.mark.parametrize("body", ["not json", 7, {"samples": [{"metric": "x", "value": 1, "at": "yesterday-ish"}]}])
def test_what_cannot_be_read_says_so(body):
    with pytest.raises(HealthError):
        read(body, IST, NOW)


def test_the_future_and_empty_messages_are_left_out():
    assert read({}, IST, NOW) == [] and read({"steps": 5, "date": "2027-06-01"}, IST, NOW) == []


@pytest.mark.skipif(not os.environ.get("CHECKME_TEST_DATABASE_URL"), reason="needs a database")
async def test_link_send_read_and_erase(factory):
    from app.health import service, tools
    from app.models import User

    async with factory() as db:
        user, other = User(email="h1@x.test", primary_provider="dev", timezone="Asia/Kolkata"), User(email="h2@x.test", primary_provider="dev")
        db.add_all([user, other])
        await db.commit()
        ctx = SimpleNamespace(db=db, user=user, used_tools=[])
        [tool] = tools.tools(ctx)
        assert json.loads(await tool.ainvoke({}))["linked"] is False
        old = await service.connect(db, user.id)
        key = await service.connect(db, user.id)
        assert await service.owner(db, old) is None and (await service.owner(db, key)).id == user.id and await service.owner(db, "") is None
        now = datetime.now(timezone.utc)
        assert await service.save(db, user.id, read({"steps": 4000, "weight": "80 kg"}, IST, now)) == 2
        await service.save(db, user.id, read({"steps": 6000}, IST, now))
        await service.save(db, user.id, read([{"metric": "pulse", "value": v, "unit": "bpm", "at": now.isoformat(), "source": s} for v, s in ((60, "a"), (80, "b"))], IST, now))
        seen = json.loads(await tool.ainvoke({}))["measures"]
        assert seen["steps"]["latest"] == 6000 and seen["pulse"]["latest"] == 70
        day = json.loads(await tool.ainvoke({"measures": ["Pulse"], "days": 2}))["measures"]["pulse"]["days"][0]
        assert (day["low"], day["high"], day["readings"]) == (60, 80, 2)
        assert (await service.overview(db, other))["measures"] == {}
        await service.disconnect(db, user.id, erase=True)
        assert await service.owner(db, key) is None and (await service.overview(db, user))["measures"] == {}
