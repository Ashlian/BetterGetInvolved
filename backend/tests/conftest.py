import os

import pytest

# Tests never call the live Scarlet Sync or Student Affairs feeds; they inject events directly.
os.environ.setdefault("LIVE_EVENTS_SYNC", "0")


@pytest.fixture(autouse=True)
def no_student_affairs_network(monkeypatch):
    """Refreshes in tests see an empty Student Affairs feed unless a test supplies one."""
    from backend import studentaffairs_events
    monkeypatch.setattr(studentaffairs_events, "get_json", lambda url, timeout=None: {"data": [], "links": {}})
