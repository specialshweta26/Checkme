"""The meeting bot (docs/MEETINGS.md "Bot") without a database or a sandbox: links, tokens, state, transcript lines, and
the in-sandbox caption tracker."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from app.meetings import bot
from app.meetings.meetbot import FLOWS, CaptionTracker, merge, zoom_web_url


@pytest.mark.parametrize(
    "url,platform",
    [
        ("https://meet.google.com/abc-defg-hij", "meet"),
        ("https://us05web.zoom.us/j/81234567890?pwd=abc", "zoom"),
        ("https://zoom.us/j/81234567890", "zoom"),
        ("https://teams.microsoft.com/l/meetup-join/19%3ameeting_x/0?context=%7b%7d", "teams"),
        ("https://teams.live.com/meet/9381234567890?p=abc", "teams"),
        ("https://acme.webex.com/acme/j.php?MTID=m123", "webex"),
        ("http://meet.google.com/abc-defg-hij", ""),  # not https
        ("https://evil.example/meet.google.com/abc-defg-hij", ""),
        ("https://meet.google.com.evil.example/abc-defg-hij", ""),
        ("https://zoom.us.evil.example/j/1", ""),
    ],
)
def test_platform_of(url, platform):
    assert bot.platform_of(url) == platform


def test_clean_join_url_rejects_non_meeting_links():
    assert bot.clean_join_url(" https://meet.google.com/abc-defg-hij ") == ("https://meet.google.com/abc-defg-hij", "meet")
    with pytest.raises(bot.BotError):
        bot.clean_join_url("https://meet.google.com/")
    with pytest.raises(bot.BotError):
        bot.clean_join_url("https://example.com/call")


def test_every_platform_has_a_flow():
    for platform in ("meet", "zoom", "teams", "webex"):
        flow = FLOWS[platform]
        assert {"pre", "name", "join", "in_call", "captions_on", "captions", "lobby", "refused", "ended"} <= set(flow)


def test_token_names_one_meeting_and_nothing_else():
    token = bot.ingest_token("m-1", 60)
    assert bot.read_token(token) == "m-1"
    assert bot.read_token(token + "x") == ""
    assert bot.read_token("garbage") == ""
    from app.agent.confirm import sign_confirm

    assert bot.read_token(sign_confirm("tool", {"meeting": "m-1"})) == ""  # another kind of signed token


def test_advance_states():
    b = bot.advance({"state": "joining"}, "waiting_admission")
    assert b["state"] == "waiting_admission"
    b = bot.advance(b, "in_call")
    assert b["state"] == "in_call" and b["in_call_at"]
    assert bot.advance(b, "", "captions off")["note"] == "captions off"
    assert bot.advance(b, "scheduled")["state"] == "in_call"  # the bot can't move itself back
    done = bot.advance(b, "ended", "the call ended")
    assert done["state"] == "ended" and done["ended_at"]
    assert bot.advance({**done, "state": "stopped"}, "in_call")["state"] == "stopped"  # stopped stays stopped


def test_add_lines_appends_with_speakers():
    transcript = [{"seq": 0, "at": 0, "text": "hello"}]
    out, added = bot.add_lines(transcript, [{"speaker": "Asha", "text": " Lumio,  what was  Q3? ", "at": 12.34},
                                            {"speaker": "Someone", "text": "ok", "at": 15}, {"text": ""}, "junk"])  # fmt: skip
    assert [a["seq"] for a in added] == [1, 2]
    assert added[0]["text"] == "Asha: Lumio, what was Q3?" and added[0]["said"] == "Lumio, what was Q3?" and added[0]["at"] == 12.3
    assert added[1]["text"] == "ok"
    assert len(out) == 3


def test_public_hides_the_sandbox_handle():
    pub = bot.public({"state": "in_call", "platform": "teams", "handle": "sbx-1", "join_url": "https://teams.live.com/meet/1"})
    assert "handle" not in pub and pub["platform_name"] == "Microsoft Teams"
    assert bot.public({}) is None


def test_bot_name_uses_first_name():
    assert bot.bot_name(SimpleNamespace(name="Asha Rao")) == "Lumio notetaker (Asha)"
    assert bot.bot_name(SimpleNamespace(display_name="Priya Shah")) == "Lumio notetaker (Priya)"  # the User model's field
    assert bot.bot_name(None) == "Lumio notetaker"


def test_zoom_links_open_the_web_client():
    assert zoom_web_url("https://us05web.zoom.us/j/81234567890?pwd=abc.1") == "https://app.zoom.us/wc/join/81234567890?pwd=abc.1"
    assert zoom_web_url("https://zoom.us/j/81234567890") == "https://app.zoom.us/wc/join/81234567890"


def test_merge_growth_correction_scroll_and_new_line():
    assert merge("we should ship", "we should ship on Friday") == "we should ship on Friday"
    assert merge("we should ship on fry day", "we should ship on Friday.") == "we should ship on Friday."
    assert merge("one two three four five", "three four five six seven") == "one two three four five six seven"
    assert merge("one two three four five", "three four") == "one two three four five"
    assert merge("we should ship on Friday", "Next topic is hiring") is None


def test_caption_tracker_finishes_lines():
    t = CaptionTracker(settle=2.0, t0=0.0)
    assert t.seen([{"speaker": "Asha", "text": "Q3 came"}], now=1.0) == []
    assert t.seen([{"speaker": "Asha", "text": "Q3 came in at 4.2 million"}], now=2.0) == []
    # Ravi starts talking while Asha's line is still on screen; Asha's settles.
    assert t.seen([{"speaker": "Asha", "text": "Q3 came in at 4.2 million"}, {"speaker": "Ravi", "text": "Great"}], now=3.0) == []
    done = t.seen([{"speaker": "Asha", "text": "Q3 came in at 4.2 million"}, {"speaker": "Ravi", "text": "Great news"}], now=4.5)
    assert done == [{"speaker": "Asha", "text": "Q3 came in at 4.2 million", "at": 1.0}]
    # Ravi's line leaves the screen: final at once.
    assert t.seen([], now=5.0) == [{"speaker": "Ravi", "text": "Great news", "at": 3.0}]
    # A new sentence from the same speaker finishes the old one.
    t.seen([{"speaker": "Asha", "text": "Let's ship on Friday"}], now=6.0)
    assert t.seen([{"speaker": "Asha", "text": "Moving on to hiring"}], now=6.5)[0]["text"] == "Let's ship on Friday"
    assert t.flush() == [{"speaker": "Asha", "text": "Moving on to hiring", "at": 6.5}]


def test_sandbox_never_asks_for_more_than_e2b_allows(monkeypatch):
    monkeypatch.setattr(bot.get_settings(), "e2b_sandbox_timeout", 3600)
    assert bot.sandbox_seconds(120) == 3600  # Hobby: one hour, extended by heartbeats
    assert bot.sandbox_seconds(20) == 35 * 60
    monkeypatch.setattr(bot.get_settings(), "e2b_sandbox_timeout", 86400)
    assert bot.sandbox_seconds(120) == 135 * 60


def test_keepalive_every_ten_minutes_until_the_time_limit(monkeypatch):
    from datetime import datetime, timedelta, timezone

    monkeypatch.setattr(bot.get_settings(), "e2b_sandbox_timeout", 3600)
    monkeypatch.setattr(bot.get_settings(), "meeting_bot_max_minutes", 120)
    t0 = datetime(2026, 12, 19, 10, 0, tzinfo=timezone.utc)
    live = {"state": "in_call", "handle": "sbx", "started_at": t0.isoformat()}
    assert bot.keepalive_due(live, t0 + timedelta(minutes=5)) == 0
    assert bot.keepalive_due(live, t0 + timedelta(minutes=11)) == 3600
    assert bot.keepalive_due({**live, "kept_alive_at": (t0 + timedelta(minutes=11)).isoformat()}, t0 + timedelta(minutes=15)) == 0
    late = bot.keepalive_due(live, t0 + timedelta(minutes=110))
    assert 0 < late <= 25 * 60  # never past the limit plus 15 minutes
    assert bot.keepalive_due({**live, "state": "ended"}, t0 + timedelta(minutes=30)) == 0
    assert bot.keepalive_due({**live, "handle": ""}, t0 + timedelta(minutes=30)) == 0


def test_start_errors_are_specific_and_hide_keys(monkeypatch):
    monkeypatch.setattr(bot.get_settings(), "e2b_api_key", "e2b_secretsecretsecret123")
    assert bot.start_error(bot.BotError("bad link")) == "bad link"
    msg = bot.start_error(RuntimeError("timeout 8100 exceeds max 3600 for key e2b_secretsecretsecret123"))
    assert "8100" in msg and "secret" not in msg


def test_only_google_sign_in_cookies_are_kept():
    from app.meetings import meetbot

    state = {"cookies": [{"name": "SID", "domain": ".google.com"}, {"name": "x", "domain": "accounts.google.com"},
                         {"name": "ad", "domain": ".doubleclick.net"}, {"name": "y", "domain": "evilgoogle.com"}],
             "origins": [{"origin": "https://meet.google.com"}]}  # fmt: skip
    kept = meetbot.google_cookies(state)
    assert [c["name"] for c in kept["cookies"]] == ["SID", "x"] and kept["origins"] == []
    assert meetbot.signed_in(kept) and not meetbot.signed_in({"cookies": [{"name": "NID"}]})


def test_signed_in_bot_skips_the_name_box_only_on_meet(tmp_path):
    from app.meetings import meetbot

    state = tmp_path / "s.json"
    state.write_text("{}")
    env = {"JOIN_URL": "https://meet.google.com/abc-defg-hij", "INGEST_URL": "http://x", "TOKEN": "t", "GOOGLE_STATE": str(state)}
    assert meetbot.Bot(env).google_state == str(state)
    assert meetbot.Bot({**env, "PLATFORM": "zoom"}).google_state == ""
    assert meetbot.Bot({**env, "GOOGLE_STATE": str(tmp_path / "missing.json")}).google_state == ""


def test_the_bot_leaves_a_call_that_is_over():
    from app.meetings.meetbot import CallOver

    left = CallOver(joined=0)
    assert not left.why(10, 0, True, False)
    assert not left.why(20, 0, False, True)
    assert not left.why(100, 0, False, True)
    assert "left" in left.why(141, 0, False, True)
    back = CallOver(joined=0, company=True)
    back.why(10, 0, False, True)
    back.why(100, 0, False, False)  # someone came back
    assert not back.why(150, 0, False, True)
    first = CallOver(joined=0)  # the bot is early: it waits for people
    assert not first.why(5, 0, False, True) and not first.why(600, 0, False, True)
    assert "nobody" in first.why(906, 0, False, True)
    over = CallOver(joined=0, end_at=1000)
    assert not over.why(900, 990, True, False)
    assert not over.why(1000, 1100, False, False)  # past its end, but people just spoke
    assert "time was over" in over.why(1201, 1300, False, False)
    silent = CallOver(joined=0)  # captions never came on: silence says nothing
    assert not silent.why(5000, 0, False, False)


def test_a_silent_bot_is_lost_and_its_minutes_are_capped(monkeypatch):
    now = datetime(2026, 12, 23, 12, 0, tzinfo=timezone.utc)
    ago = lambda **k: (now - timedelta(**k)).isoformat()  # noqa: E731
    assert not bot.lost({"state": "joining", "started_at": ago(minutes=3)}, now)
    assert bot.lost({"state": "joining", "started_at": ago(minutes=16)}, now)
    assert not bot.lost({"state": "in_call", "started_at": ago(minutes=50), "seen_at": ago(minutes=1)}, now)
    assert bot.lost({"state": "in_call", "started_at": ago(minutes=50), "seen_at": ago(minutes=6)}, now)
    assert not bot.lost({"state": "ended", "started_at": ago(days=6)}, now)
    never = bot.closed_out({"state": "joining", "started_at": ago(days=6)})
    assert never["state"] == "failed" and bot.bot_minutes(never) == 0
    was = bot.closed_out({"state": "in_call", "in_call_at": ago(minutes=40), "started_at": ago(minutes=42), "seen_at": ago(minutes=10)})
    assert was["state"] == "ended" and bot.bot_minutes(was) == 32
    assert bot.bot_minutes({"started_at": ago(days=6), "ended_at": now.isoformat()}) == bot.max_minutes() + 15


def test_a_call_in_two_calendars_gets_one_bot():
    from app.meetings import autojoin

    now = datetime(2026, 12, 23, 9, 55, tzinfo=timezone.utc)
    e = {"join_url": "https://meet.google.com/abc-defg-hij", "start_iso": "2026-12-23T10:00:00+00:00"}
    twice = [{**e, "event_id": "a"}, {**e, "event_id": "b", "start_iso": "2026-12-23T15:30:00+05:30"}]
    got = autojoin.wanted(twice, now, set(), set())
    assert len(got) == 1
    taken = autojoin.taken_keys([type("M", (), {"bot": {"join_url": e["join_url"], "at": e["start_iso"]}, "event": {}})()])
    assert not autojoin.wanted(twice, now, set(), taken)
