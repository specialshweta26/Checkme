from types import SimpleNamespace

from app.connectors.platform import platform_needs_sync


def test_platform_skips_fresh_sync():
    now = SimpleNamespace(health="ok", last_synced_at=__import__("datetime").datetime.now(__import__("datetime").timezone.utc))
    assert platform_needs_sync(now) is False
    stale = SimpleNamespace(health="pending", last_synced_at=None)
    assert platform_needs_sync(stale) is True
