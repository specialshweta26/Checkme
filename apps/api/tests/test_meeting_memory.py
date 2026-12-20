"""Meeting memory and briefs, the pure parts: the memory text, title topics, how related an earlier meeting is, and
the mail search."""

from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace

from app.meetings import service


def _m(title, event=None, notes=None):
    return SimpleNamespace(title=title, event=event or {}, notes=notes or {"summary": "s"},
                           started_at=datetime(2026, 12, 1, tzinfo=timezone.utc), created_at=None)  # fmt: skip


def test_memory_text_says_what_who_and_outcomes():
    m = _m("Acme pricing", {"attendees": ["Asha Rao <asha@acme.com>", "bob@acme.com"]},
           {"summary": "Agreed on tiered pricing.", "decisions": ["Tier 2 at $40"],
            "action_items": [{"task": "Send deck", "owner": "Asha", "due": "Friday"}], "open_questions": ["Discount?"]})  # fmt: skip
    text = service.memory_text(m)
    assert text.startswith("Meeting “Acme pricing” on 01 Dec 2026 with Asha Rao, bob@acme.com: Agreed on tiered pricing.")
    assert "Decisions: Tier 2 at $40" in text and "Send deck (Asha, Friday)" in text and "Open questions: Discount?" in text


def test_topic_words_drop_filler():
    assert service.topic_words("Weekly sync: Acme pricing review") == ["acme", "pricing"]


def test_related_score_prefers_same_series_people_and_topic():
    event = {"event_id": "abc_20261220", "title": "Acme pricing", "attendees": ["asha@acme.com"]}
    same_series = _m("Something", {"event_id": "abc_20261213"})
    same_people = _m("Other", {"attendees": ["Asha <asha@acme.com>"]})
    same_topic = _m("Acme pricing follow-up")
    unrelated = _m("Dentist")
    scores = [service.related_score(event, m) for m in (same_series, same_people, same_topic, unrelated)]
    assert scores[0] >= 3 and scores[1] >= 1 and scores[2] >= 1 and scores[3] == 0


def test_mail_query_uses_topic_and_people():
    q = service.mail_query({"title": "Acme pricing", "organizer": "me@x.com", "attendees": ["me@x.com", "Asha <asha@acme.com>"]})
    assert q == "(acme OR pricing) (from:asha@acme.com OR to:asha@acme.com) newer_than:90d"
    assert service.mail_query({"title": "sync"}) == ""


def test_account_of_reads_google_list_accounts():
    from app.meetings.meetbot import account_of

    body = '["gaia.l.a.r",[["gaia.l.a",1,"Note Taker","notetaker.bot@example.com","https://lh3/x",1,1,0]]]'
    assert account_of(body) == "notetaker.bot@example.com"
    assert account_of('["gaia.l.a.r",[]]') == ""


def test_has_signin_reads_cookie_names_only(tmp_path):
    import sqlite3

    from app.meetings.meetbot import has_signin

    (tmp_path / "Default" / "Network").mkdir(parents=True)
    con = sqlite3.connect(tmp_path / "Default" / "Network" / "Cookies")
    con.execute("CREATE TABLE cookies (host_key TEXT, name TEXT, encrypted_value BLOB)")
    con.execute("INSERT INTO cookies VALUES ('.google.com', 'NID', x'00')")
    con.commit()
    assert not has_signin(str(tmp_path))
    con.execute("INSERT INTO cookies VALUES ('.youtube.com', 'SID', x'00')")
    con.commit()
    assert not has_signin(str(tmp_path))  # only google.com counts
    con.execute("INSERT INTO cookies VALUES ('.google.com', '__Secure-1PSID', x'00')")
    con.commit()
    con.close()
    assert has_signin(str(tmp_path))


class _FakePage:
    """Just enough of a Playwright page for the bot's call-ended and captions logic."""

    def __init__(self, present=True, captions_off=False):
        self.present, self.captions_off, self.keys, self.clicks = present, captions_off, [], []
        page = self

        class Kb:
            def press(self, k):
                page.keys.append(k)

        class Mouse:
            def move(self, *a):
                pass

        self.keyboard, self.mouse = Kb(), Mouse()

    def locator(self, sel):
        page = self

        class L:
            first = None

            def count(self):
                if "turn off captions" in sel:
                    return 1 if page.captions_off else 0
                return 1 if page.present else 0

            def is_visible(self, timeout=0):
                return False  # Meet hides its toolbar while the mouse is still

        loc = L()
        loc.first = loc
        return loc

    def get_by_role(self, role, name=None):
        return self.locator(f"{role}:{name.pattern if name else ''}")


def _bot(platform="meet"):
    from app.meetings.meetbot import Bot

    return Bot({"JOIN_URL": "https://meet.google.com/abc-defg-hij", "PLATFORM": platform, "INGEST_URL": "http://x", "TOKEN": "t"})


def test_captions_key_is_never_pressed_when_captions_are_already_on():
    b = _bot()
    on = _FakePage(captions_off=True)
    assert b._turn_on_captions(on) and on.keys == []
    off = _FakePage(captions_off=False)
    assert b._turn_on_captions(off) and off.keys == ["c"]


def test_a_hidden_toolbar_still_counts_as_in_the_call():
    b = _bot()
    assert b._present(_FakePage(present=True), b.flow["in_call"])
    assert not b._present(_FakePage(present=False), b.flow["in_call"])


def test_meet_refusal_without_sign_in_says_how_to_fix_it():
    assert "Sign in the bot's Google account" in _bot()._refusal("You can't join this video call")
    assert _bot("zoom")._refusal("meeting has ended") == "meeting has ended"
