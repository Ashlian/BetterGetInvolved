"""Phone push notifications: subscriptions, delivery, notification text, and mutes."""

import base64
import json
import os
from contextlib import ExitStack
from types import SimpleNamespace

import pytest
import requests
from fastapi import HTTPException
from fastapi.testclient import TestClient

from backend import push
from backend.app import create_app
from backend.db import SQLite
from test_api import ORIGIN, club, event
from test_auth import DOMAIN, fake_verifier, google
from test_messaging import ask, dm, own
from test_profile import sign_in


SUB = {"endpoint": "https://fcm.googleapis.com/fcm/send/device-1", "keys": {"p256dh": "B" * 87, "auth": "A" * 22}}


class FakeSender:
    def __init__(self):
        self.sent, self.status, self.raise_for = [], {}, set()

    def __call__(self, subscription, data):
        endpoint = subscription["endpoint"]
        self.sent.append((endpoint, json.loads(data)))
        if endpoint in self.raise_for:
            raise RuntimeError("push service unreachable")
        return self.status.get(endpoint, 201)


def seed(tmp_path):
    path = tmp_path / "seed.json"
    path.write_text(json.dumps({"clubs": [club("chess", "Chess Club"), club("bio", "Biology Society", category="Science")], "events": [event("meetup", club_id="chess")]}))
    return path


@pytest.fixture
def api(tmp_path):
    db, sender = tmp_path / "push.db", FakeSender()
    app = create_app(db_path=db, seed_path=seed(tmp_path), google_client_id="test-client", google_verifier=fake_verifier, push_sender=sender, vapid_public_key="test-public-key")
    with TestClient(app, headers=ORIGIN, base_url="https://testserver") as client:
        yield client, db, sender, app


def subscribe(client, sub=SUB):
    return client.put("/api/push/subscription", json=sub)


def rows(db):
    with SQLite(db).connect() as conn:
        return [dict(r) for r in conn.execute("SELECT endpoint,user_id,session_hash FROM push_subscriptions ORDER BY created_at")]


def test_config_reports_the_public_key(api):
    assert api[0].get("/api/push/config").json() == {"public_key": "test-public-key"}


def test_subscribing_requires_sign_in(api):
    assert subscribe(api[0]).status_code == 401


def test_subscribe_is_idempotent_and_unsubscribe_removes_only_your_own(api):
    client, db, _, app = api
    a = sign_in(client, 1)
    assert subscribe(client).status_code == 200 and subscribe(client).status_code == 200
    assert [r["user_id"] for r in rows(db)] == [a["id"]]
    # B signs in on another browser: switching accounts here would sign A out and drop A's device.
    with TestClient(app, headers=ORIGIN, base_url="https://testserver") as other:
        sign_in(other, 2)
        assert other.request("DELETE", "/api/push/subscription", json={"endpoint": SUB["endpoint"]}).status_code == 200
    assert [r["user_id"] for r in rows(db)] == [a["id"]]   # B can't remove A's device
    assert client.request("DELETE", "/api/push/subscription", json={"endpoint": SUB["endpoint"]}).status_code == 200
    assert rows(db) == []


def test_only_push_service_endpoints_are_accepted(api):
    client, *_ = api
    sign_in(client, 1)
    for bad in ("http://fcm.googleapis.com/x", "https://169.254.169.254/x", "https://localhost/x",
                "https://fcm.googleapis.com.evil.example/x", "https://evilpush.apple.com/x", "https://x" + "a" * 1100,
                "https://fcm.googleapis.com:8443/x", "https://user@fcm.googleapis.com/x", "not a url"):
        assert subscribe(client, {**SUB, "endpoint": bad}).status_code == 422, bad
    for good in ("https://web.push.apple.com/abc", "https://api.push.apple.com/abc",
                 "https://updates.push.services.mozilla.com/wpush/v2/abc", "https://wns2-bl2p.notify.windows.com/w/?token=abc"):
        assert subscribe(client, {**SUB, "endpoint": good}).status_code == 200, good
    assert subscribe(client, {**SUB, "keys": {"p256dh": "not base64!", "auth": "A" * 22}}).status_code == 422
    assert subscribe(client, {**SUB, "keys": {"p256dh": "B" * 129, "auth": "A" * 22}}).status_code == 422
    assert subscribe(client, {"endpoint": SUB["endpoint"]}).status_code == 422


def test_each_account_keeps_at_most_ten_devices(api):
    client, db, *_ = api
    sign_in(client, 1)
    for n in range(12):
        subscribe(client, {**SUB, "endpoint": f"https://fcm.googleapis.com/fcm/send/d{n}"})
    assert [r["endpoint"].rsplit("/", 1)[1] for r in rows(db)] == [f"d{n}" for n in range(2, 12)]


def test_logout_removes_this_sessions_subscriptions(api):
    client, db, *_ = api
    sign_in(client, 1)
    subscribe(client)
    assert rows(db)[0]["session_hash"]
    client.post("/api/auth/logout")
    assert rows(db) == []


def test_same_device_moves_to_the_new_account(api):
    # A's session is still alive (e.g. it expired rather than signed out); B subscribes the same browser.
    client, db, _, app = api
    sign_in(client, 1)
    subscribe(client)
    with TestClient(app, headers=ORIGIN, base_url="https://testserver") as other:
        b = sign_in(other, 2)
        subscribe(other)
    assert [r["user_id"] for r in rows(db)] == [b["id"]]


def test_deleting_the_account_removes_its_devices(api):
    client, db, *_ = api
    sign_in(client, 1)
    subscribe(client)
    client.delete("/api/auth/me")
    assert rows(db) == []


def test_push_responses_are_not_cached(api):
    assert api[0].get("/api/push/config").headers["Cache-Control"] == "no-store"


# --- Delivery ---------------------------------------------------------------

PAYLOAD = {"title": "KnightLyfe", "body": "hi", "url": "/inbox", "tag": "t"}
KEYS = [("category", "messages"), ("conversation", "c1")]


def ping_route(app, user_id, keys=KEYS):
    app.add_api_route("/api/test/ping", lambda: push.queue([user_id], PAYLOAD, keys) or {"ok": True}, methods=["POST"])


def mute(db, user_id, kind, target):
    with SQLite(db).connect() as conn:
        conn.execute("INSERT INTO push_mutes VALUES (?,?,?,?)", (user_id, kind, target, "2026-12-03T00:00:00+00:00"))


def test_queued_pushes_are_sent_after_the_request(api):
    client, db, sender, app = api
    a = sign_in(client, 1)
    subscribe(client)
    ping_route(app, a["id"])
    assert client.post("/api/test/ping").status_code == 200
    assert sender.sent == [(SUB["endpoint"], {**PAYLOAD, "badge": 0})]  # nothing unread yet


def test_every_device_of_every_recipient_gets_the_push(api):
    client, db, sender, app = api
    a = sign_in(client, 1)
    subscribe(client)
    subscribe(client, {**SUB, "endpoint": "https://web.push.apple.com/phone"})
    with TestClient(app, headers=ORIGIN, base_url="https://testserver") as other:
        b = sign_in(other, 2)
        subscribe(other, {**SUB, "endpoint": "https://fcm.googleapis.com/fcm/send/b"})
    app.add_api_route("/api/test/both", lambda: push.queue([a["id"], b["id"]], PAYLOAD, KEYS) or {"ok": True}, methods=["POST"])
    assert client.post("/api/test/both").status_code == 200
    assert sorted(e for e, _ in sender.sent) == sorted([SUB["endpoint"], "https://web.push.apple.com/phone", "https://fcm.googleapis.com/fcm/send/b"])


def test_a_matching_mute_skips_the_recipient(api):
    client, db, sender, app = api
    a = sign_in(client, 1)
    subscribe(client)
    ping_route(app, a["id"])
    mute(db, a["id"], "conversation", "c2")
    client.post("/api/test/ping")
    assert len(sender.sent) == 1                      # a different chat's mute doesn't apply
    mute(db, a["id"], "conversation", "c1")
    client.post("/api/test/ping")
    assert len(sender.sent) == 1                      # this chat is muted now


def test_failed_requests_send_nothing(api):
    client, db, sender, app = api
    a = sign_in(client, 1)
    subscribe(client)

    def fail():
        push.queue([a["id"]], PAYLOAD, KEYS)
        raise HTTPException(409, "nope")
    app.add_api_route("/api/test/fail", fail, methods=["POST"])
    assert client.post("/api/test/fail").status_code == 409
    assert sender.sent == []


def test_gone_subscriptions_are_deleted_and_errors_are_ignored(api):
    client, db, sender, app = api
    a = sign_in(client, 1)
    ping_route(app, a["id"])
    for n in (404, 410, 500, 0):
        subscribe(client, {**SUB, "endpoint": f"https://fcm.googleapis.com/fcm/send/s{n}"})
    sender.status = {f"https://fcm.googleapis.com/fcm/send/s{n}": n for n in (404, 410, 500)}
    sender.raise_for = {"https://fcm.googleapis.com/fcm/send/s0"}
    assert client.post("/api/test/ping").status_code == 200
    assert len(sender.sent) == 4
    assert sorted(r["endpoint"].rsplit("/", 1)[1] for r in rows(db)) == ["s0", "s500"]


def test_queue_outside_a_request_does_nothing():
    push.queue(["someone"], PAYLOAD, KEYS)  # scripts call notify() with no request around them
    assert push.pending.get() is None


def test_no_sender_means_nothing_is_sent(tmp_path):
    app = create_app(db_path=tmp_path / "quiet.db", seed_path=seed(tmp_path), google_client_id="test-client", google_verifier=fake_verifier, vapid_public_key=None)
    with TestClient(app, headers=ORIGIN, base_url="https://testserver") as client:
        assert client.get("/api/push/config").json() == {"public_key": None}
        a = sign_in(client, 1)
        assert subscribe(client).status_code == 200
        ping_route(app, a["id"])
        assert client.post("/api/test/ping").status_code == 200


# --- What gets pushed -------------------------------------------------------
# Every person gets their own browser: switching accounts on one would sign the last one out,
# which (correctly) removes that device's subscription.

@pytest.fixture
def people(api):
    _, db, sender, app = api
    with ExitStack() as stack:
        def person(n):
            client = stack.enter_context(TestClient(app, headers=ORIGIN, base_url="https://testserver"))
            user = sign_in(client, n)
            assert client.put("/api/profile", json={"display_name": f"Student {n}"}).status_code == 200
            assert subscribe(client, {**SUB, "endpoint": device(n)}).status_code == 200
            return client, {**user, "display_name": f"Student {n}"}
        yield person, db, sender


def device(n):
    return f"https://fcm.googleapis.com/fcm/send/u{n}"


def received(sender, n):
    """What person n's phone showed (the unread badge is checked separately)."""
    return [{k: v for k, v in payload.items() if k != "badge"} for endpoint, payload in sender.sent if endpoint == device(n)]


def befriend(one, two, two_netid, one_netid):
    one.put(f"/api/friends/{two_netid}")
    two.put(f"/api/friends/{one_netid}")


def test_direct_message_pushes_with_a_preview(people):
    person, db, sender = people
    (a, _), (b, two) = person(1), person(2)
    cid = dm(a, two).json()["id"]
    assert received(sender, 2) == [{"title": "Student 1", "body": "Hi!", "url": "/inbox", "tag": f"conversation:{cid}"}]
    assert received(sender, 1) == []


def test_long_messages_are_previewed_in_100_characters(people):
    person, db, sender = people
    (a, one), (b, two) = person(1), person(2)
    text = ("Line one of the plan\n\nand   line two\t" * 20)[:300].strip()
    dm(a, two, text)
    flat = " ".join(text.split())
    assert received(sender, 2)[0]["body"] == flat[:100] + "…"
    exact = "y" * 100
    b.post(f"/api/conversations/{dm(b, one, 'x').json()['id']}/messages", json={"body": exact})
    assert received(sender, 1)[-1]["body"] == exact  # 100 characters fit without an ellipsis


def test_group_and_club_messages_reach_the_right_people(people):
    person, db, sender = people
    (a, one), (b, two), (c, three) = person(1), person(2), person(3)
    befriend(a, b, "s2", "s1")
    befriend(a, c, "s3", "s1")
    sender.sent.clear()
    group = a.post("/api/conversations/group", json={"members": ["s2", "s3"], "body": "Hello group"})
    assert group.status_code == 201, group.text
    expected = {"title": "Group chat", "body": "Student 1: Hello group", "url": "/inbox", "tag": f"conversation:{group.json()['id']}"}
    assert received(sender, 2) == [expected] and received(sender, 3) == [expected] and received(sender, 1) == []
    a.put(f"/api/conversations/{group.json()['id']}/name", json={"name": "Study buddies"})
    b.post(f"/api/conversations/{group.json()['id']}/messages", json={"body": "Hi all"})
    assert received(sender, 1)[-1]["title"] == "Study buddies" and received(sender, 1)[-1]["body"] == "Student 2: Hi all"

    (boss, boss_user), (deputy, deputy_user) = person(4), person(5)
    own(db, boss_user)
    own(db, deputy_user)
    sender.sent.clear()
    cid = ask(a, "When do you meet?").json()["id"]
    question = {"title": "Chess Club", "body": "Student 1: When do you meet?", "url": "/inbox", "tag": f"conversation:{cid}"}
    assert received(sender, 4) == [question] and received(sender, 5) == [question] and received(sender, 1) == []
    sender.sent.clear()
    boss.post(f"/api/conversations/{cid}/messages", json={"body": "Fridays at 8"})
    assert received(sender, 1) == [{"title": "Chess Club", "body": "Fridays at 8", "url": "/inbox", "tag": f"conversation:{cid}"}]
    assert received(sender, 4) == [] and received(sender, 5) == []


def test_message_pushes_skip_the_author_and_blocked_people(people):
    person, db, sender = people
    (a, one), (b, two), (c, three) = person(1), person(2), person(3)
    befriend(a, b, "s2", "s1")
    befriend(a, c, "s3", "s1")
    gid = a.post("/api/conversations/group", json={"members": ["s2", "s3"]}).json()["id"]
    assert c.put(f"/api/users/{one['id']}/block").status_code == 200
    sender.sent.clear()
    assert a.post(f"/api/conversations/{gid}/messages", json={"body": "Anyone free?"}).status_code == 201
    assert len(received(sender, 2)) == 1 and received(sender, 3) == [] and received(sender, 1) == []
    sender.sent.clear()
    c.post(f"/api/conversations/{gid}/messages", json={"body": "Me"})  # blocked either way
    assert received(sender, 1) == [] and len(received(sender, 2)) == 1


def test_notifications_push_with_inbox_wording_and_links(people):
    person, db, sender = people
    (a, one), (b, two) = person(1), person(2)
    a.put("/api/friends/s2")
    assert received(sender, 2) == [{"title": "KnightLyfe", "body": "Student 1 sent you a friend request", "url": "/u/s1", "tag": f"friend_request:{one['id']}"}]
    b.put("/api/friends/s1")
    assert received(sender, 1) == [{"title": "KnightLyfe", "body": "Student 2 accepted your friend request", "url": "/u/s2", "tag": f"friend_accepted:{two['id']}"}]
    post = b.post("/api/forums", json={"club_id": "bio", "title": "Lab partners", "body": "Anyone?"}).json()
    a.post(f"/api/forums/{post['id']}/comments", json={"body": "Me!"})
    assert received(sender, 2)[-1] == {"title": "KnightLyfe", "body": "Student 1 commented on your post", "url": f"/forums/{post['id']}", "tag": f"comment:{post['id']}"}
    own(db, one)
    assert a.post("/api/officer/clubs/chess/managers", json={"netid": "s2"}).status_code == 201
    assert received(sender, 2)[-1] == {"title": "KnightLyfe", "body": "Student 1 made you a manager of Chess Club", "url": "/clubs/chess", "tag": "manager_added:chess"}
    sender.sent.clear()
    (c, _) = person(3)
    c.post(f"/api/forums/{post['id']}/comments", json={"body": "Me too"})
    assert received(sender, 1) == [{"title": "KnightLyfe", "body": "Student 3 replied in a discussion you joined", "url": f"/forums/{post['id']}", "tag": f"reply:{post['id']}"}]


def test_event_and_announcement_wording(people):
    person, db, sender = people
    (boss, boss_user), (b, _) = person(1), person(2)
    own(db, boss_user)
    b.post("/api/clubs/chess/follow")
    b.post("/api/events/meetup/rsvp", json={"status": "going"})
    post = boss.post("/api/forums", json={"club_id": "chess", "title": "Tournament", "body": "Friday"}).json()
    assert received(sender, 2) == [{"title": "KnightLyfe", "body": "Chess Club posted an announcement", "url": f"/forums/{post['id']}", "tag": f"announcement:{post['id']}"}]
    sender.sent.clear()
    boss.patch("/api/officer/events/meetup", json={"location": "Room 2"})
    boss.patch("/api/officer/events/meetup", json={"status": "cancelled"})
    boss.patch("/api/officer/events/meetup", json={"status": "scheduled"})
    assert [p["body"] for p in received(sender, 2)] == ["The time or place changed for an event on your list", "An event on your list was cancelled", "A cancelled event on your list is back on"]
    assert {p["url"] for p in received(sender, 2)} == {"/events/meetup"}
    sender.sent.clear()
    created = boss.post("/api/officer/events", json={"club_id": "chess", "title": "Blitz night", "description": "Fast games all evening.", "starts_at": "2027-01-10T18:00:00-05:00", "ends_at": "2027-01-10T20:00:00-05:00", "campus": "Busch", "location": "SERC 100", "category": "Games", "cost": 0, "beginner_friendly": True, "accessibility": "Step-free"}).json()
    assert received(sender, 2) == [{"title": "KnightLyfe", "body": "Chess Club added an event", "url": f"/events/{created['id']}", "tag": f"event_new:{created['id']}"}]
    assert received(sender, 1) == []  # never about your own actions


def test_mutes_and_categories_silence_only_what_they_name(people):
    person, db, sender = people
    (boss, boss_user), (b, two), (c, three) = person(1), person(2), person(3)
    own(db, boss_user)
    own(db, boss_user, "bio")
    for club_id in ("chess", "bio"):
        b.post(f"/api/clubs/{club_id}/follow")
    b.post("/api/events/meetup/rsvp", json={"status": "going"})
    mute(db, two["id"], "club", "chess")
    boss.post("/api/forums", json={"club_id": "chess", "title": "Tournament", "body": "Friday"})
    assert received(sender, 2) == []                                   # muted club's announcement
    boss.post("/api/forums", json={"club_id": "bio", "title": "Lab", "body": "Monday"})
    assert len(received(sender, 2)) == 1                               # another club still pushes
    boss.patch("/api/officer/events/meetup", json={"status": "cancelled"})
    assert received(sender, 2)[-1]["body"] == "An event on your list was cancelled"  # RSVPed: not silenced by the club mute
    sender.sent.clear()
    mute(db, two["id"], "category", "friends")
    c.put("/api/friends/s2")
    assert received(sender, 2) == []
    cid = dm(c, two).json()["id"]
    assert len(received(sender, 2)) == 1                               # messages still push
    mute(db, two["id"], "conversation", cid)
    b.post(f"/api/conversations/{cid}/messages", json={"body": "Hey"})
    c.post(f"/api/conversations/{cid}/messages", json={"body": "Muted now"})
    assert len(received(sender, 2)) == 1
    kinds = [n["kind"] for n in b.get("/api/inbox").json()["notifications"]]
    assert "announcement" in kinds and "friend_request" in kinds       # the Inbox still shows everything
    assert b.get("/api/inbox/unread").json()["messages"] == 1          # and still counts it


def test_muting_a_thread_silences_only_that_thread(people):
    person, db, sender = people
    (a, one), (b, two) = person(1), person(2)
    first = b.post("/api/forums", json={"club_id": "bio", "title": "One", "body": "First"}).json()
    second = b.post("/api/forums", json={"club_id": "bio", "title": "Two", "body": "Second"}).json()
    mute(db, two["id"], "post", first["id"])
    a.post(f"/api/forums/{first['id']}/comments", json={"body": "Hi"})
    a.post(f"/api/forums/{second['id']}/comments", json={"body": "Hi"})
    assert [p["url"] for p in received(sender, 2)] == [f"/forums/{second['id']}"]


def test_long_names_are_cut_to_120_characters(people):
    person, db, sender = people
    (a, one), (b, two) = person(1), person(2)
    with SQLite(db).connect() as conn:
        conn.execute("UPDATE users SET display_name=? WHERE id=?", ("N" * 200, one["id"]))
        conn.execute("UPDATE clubs SET payload=? WHERE id='chess'", (json.dumps({**club("chess", "C" * 200)}),))
    a.put("/api/friends/s2")
    befriend(a, b, "s2", "s1")
    a.post("/api/conversations/group", json={"members": ["s2"], "body": "z" * 300})
    dm(a, two, "z" * 300)
    for payload in received(sender, 2):
        assert len(payload["title"]) <= 120 and len(payload["body"]) <= 120, payload
    assert received(sender, 2)


def test_missing_names_read_someone():
    from backend import push as module
    assert module.name_or_someone(None) == "Someone" and module.name_or_someone("  ") == "Someone"


# --- Preferences ------------------------------------------------------------

ALL_ON = {"messages": True, "announcements": True, "events": True, "forums": True, "friends": True, "management": True}


def test_preferences_start_with_everything_on(api):
    client, *_ = api
    sign_in(client, 1)
    assert client.get("/api/push/preferences").json() == {"categories": ALL_ON, "muted": {"club": [], "conversation": [], "post": []}}


def test_preferences_require_sign_in(api):
    client, *_ = api
    assert client.get("/api/push/preferences").status_code == 401
    assert client.put("/api/push/categories/events", json={"enabled": False}).status_code == 401
    assert client.put("/api/push/mutes/club/chess").status_code == 401


def test_category_switches_round_trip(api):
    client, *_ = api
    sign_in(client, 1)
    off = client.put("/api/push/categories/events", json={"enabled": False})
    assert off.status_code == 200 and off.json()["categories"] == {**ALL_ON, "events": False}
    assert client.put("/api/push/categories/events", json={"enabled": False}).json()["categories"]["events"] is False  # idempotent
    assert client.put("/api/push/categories/events", json={"enabled": True}).json()["categories"] == ALL_ON
    assert client.put("/api/push/categories/spam", json={"enabled": False}).status_code == 422
    assert client.put("/api/push/categories/events", json={"enabled": "nope"}).status_code == 422
    assert client.put("/api/push/categories/events", json={}).status_code == 422


def test_turning_a_category_off_stops_its_pushes(people):
    person, db, sender = people
    (a, one), (b, two) = person(1), person(2)
    b.put("/api/push/categories/friends", json={"enabled": False})
    a.put("/api/friends/s2")
    assert received(sender, 2) == []
    b.put("/api/push/categories/friends", json={"enabled": True})
    a.delete("/api/friends/s2")
    a.put("/api/friends/s2")
    assert len(received(sender, 2)) == 1


def test_mute_and_unmute_a_club_and_a_thread(api):
    client, *_ = api
    sign_in(client, 1)
    muted = client.put("/api/push/mutes/club/chess")
    assert muted.status_code == 200 and muted.json()["muted"]["club"] == ["chess"]
    assert client.put("/api/push/mutes/club/chess").json()["muted"]["club"] == ["chess"]  # idempotent
    assert client.delete("/api/push/mutes/club/chess").json()["muted"]["club"] == []
    assert client.put("/api/push/mutes/club/nope").status_code == 404
    post = client.post("/api/forums", json={"club_id": "bio", "title": "Lab", "body": "Partners?"}).json()
    assert client.put(f"/api/push/mutes/post/{post['id']}").json()["muted"]["post"] == [post["id"]]
    assert client.put("/api/push/mutes/post/missing").status_code == 404
    assert client.put("/api/push/mutes/user/chess").status_code == 422
    assert client.put("/api/push/mutes/category/messages").status_code == 422  # categories have their own switch
    client.delete(f"/api/forums/{post['id']}")
    assert client.delete(f"/api/push/mutes/post/{post['id']}").json()["muted"]["post"] == []  # unmuting a deleted thread works


def test_only_participants_can_mute_a_chat(people):
    person, db, sender = people
    (a, one), (b, two), (c, three) = person(1), person(2), person(3)
    cid = dm(a, two).json()["id"]
    assert c.put(f"/api/push/mutes/conversation/{cid}").status_code == 404
    assert c.get("/api/push/preferences").json()["muted"]["conversation"] == []
    muted = b.put(f"/api/push/mutes/conversation/{cid}")
    assert muted.status_code == 200 and muted.json()["muted"]["conversation"] == [cid]
    a.post(f"/api/conversations/{cid}/messages", json={"body": "again"})
    sender.sent.clear()
    a.post(f"/api/conversations/{cid}/messages", json={"body": "and again"})
    assert received(sender, 2) == []


def test_mutes_belong_to_each_student(people):
    person, db, sender = people
    (a, one), (b, two) = person(1), person(2)
    a.put("/api/push/mutes/club/chess")
    a.put("/api/push/categories/events", json={"enabled": False})
    assert b.get("/api/push/preferences").json() == {"categories": ALL_ON, "muted": {"club": [], "conversation": [], "post": []}}


# --- Real sender ------------------------------------------------------------

def b64(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def browser_keys():
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
    p256dh = b64(ec.generate_private_key(ec.SECP256R1()).public_key().public_bytes(Encoding.X962, PublicFormat.UncompressedPoint))
    return {"p256dh": p256dh, "auth": b64(os.urandom(16))}


def raw_vapid_key():
    """A private key the way `npx web-push generate-vapid-keys` prints it."""
    from cryptography.hazmat.primitives.asymmetric import ec
    return b64(ec.generate_private_key(ec.SECP256R1()).private_numbers().private_value.to_bytes(32, "big"))


def test_webpush_sender_signs_with_web_push_cli_keys(monkeypatch):
    seen = {}

    def fake_post(url, data=None, headers=None, timeout=None, **_):
        seen.update(url=url, data=data, headers=headers, timeout=timeout)
        return SimpleNamespace(status_code=201, text="", reason="Created", headers={})
    monkeypatch.setattr(requests, "post", fake_post)
    status = push.webpush_sender(raw_vapid_key(), "mailto:test@example.com")({"endpoint": "https://fcm.googleapis.com/fcm/send/x", "keys": browser_keys()}, '{"title":"KnightLyfe"}')
    assert status == 201 and seen["url"] == "https://fcm.googleapis.com/fcm/send/x"
    assert seen["headers"]["Authorization"].startswith("vapid ") and seen["headers"]["ttl"] == "86400"
    assert seen["timeout"] == 5 and b"KnightLyfe" not in seen["data"]  # the body is encrypted for the browser


def test_webpush_sender_reports_the_push_service_status(monkeypatch):
    monkeypatch.setattr(requests, "post", lambda *a, **k: SimpleNamespace(status_code=410, text="gone", reason="Gone", headers={}))
    send = push.webpush_sender(raw_vapid_key(), "mailto:test@example.com")
    assert send({"endpoint": "https://fcm.googleapis.com/fcm/send/x", "keys": browser_keys()}, "{}") == 410


def test_sender_is_configured_from_the_environment(monkeypatch, tmp_path):
    for name in ("VAPID_PUBLIC_KEY", "VAPID_PRIVATE_KEY", "VAPID_SUBJECT"):
        monkeypatch.delenv(name, raising=False)
    assert push.sender_from_env() is None
    monkeypatch.setenv("VAPID_PUBLIC_KEY", "public")
    monkeypatch.setenv("VAPID_PRIVATE_KEY", raw_vapid_key())
    assert push.sender_from_env() is None  # all three are needed
    monkeypatch.setenv("VAPID_SUBJECT", "mailto:test@example.com")
    assert callable(push.sender_from_env())


def test_half_configured_push_stays_off(monkeypatch, tmp_path):
    # A public key without a working private key would show a button that can never deliver.
    monkeypatch.setenv("VAPID_PUBLIC_KEY", "public")
    monkeypatch.setenv("VAPID_PRIVATE_KEY", "not a key")
    monkeypatch.setenv("VAPID_SUBJECT", "mailto:test@example.com")
    assert push.sender_from_env() is None  # a bad key is logged, never a crash at startup
    app = create_app(db_path=tmp_path / "half.db", seed_path=seed(tmp_path), google_client_id="test-client", google_verifier=fake_verifier)
    with TestClient(app, headers=ORIGIN, base_url="https://testserver") as client:
        assert client.get("/api/push/config").json() == {"public_key": None}


# --- Unread badge -----------------------------------------------------------

def badges(sender, n):
    return [payload["badge"] for endpoint, payload in sender.sent if endpoint == device(n)]


def test_pushes_carry_the_recipients_unread_total(people):
    person, db, sender = people
    (a, one), (b, two) = person(1), person(2)
    cid = dm(b, one, "hi").json()["id"]          # B wrote first, so A may send more than one
    assert badges(sender, 1) == [1]
    a.post(f"/api/conversations/{cid}/messages", json={"body": "one"})
    a.post(f"/api/conversations/{cid}/messages", json={"body": "two"})
    assert badges(sender, 2) == [1, 2]
    b.post(f"/api/conversations/{cid}/read")
    a.put("/api/friends/s2")
    assert badges(sender, 2) == [1, 2, 1]       # just the friend request now


def test_each_recipient_gets_their_own_count(people):
    person, db, sender = people
    (a, one), (b, two), (c, three) = person(1), person(2), person(3)
    befriend(a, b, "s2", "s1")
    befriend(a, c, "s3", "s1")
    c.post("/api/notifications/read", json={})  # C has read everything; B still has A's friend request unread
    sender.sent.clear()
    a.post("/api/conversations/group", json={"members": ["s2", "s3"], "body": "Hello group"})
    assert badges(sender, 2) == [2] and badges(sender, 3) == [1]


def test_a_real_push_decrypts_on_the_device(monkeypatch, tmp_path):
    """The whole path with real keys and real encryption: a DM → the API → Web Push → the phone reads it."""
    import http_ece
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
    phone_key, auth = ec.generate_private_key(ec.SECP256R1()), os.urandom(16)
    phone = {"p256dh": b64(phone_key.public_key().public_bytes(Encoding.X962, PublicFormat.UncompressedPoint)), "auth": b64(auth)}
    posted = []
    monkeypatch.setattr(requests, "post", lambda url, data=None, headers=None, timeout=None, **_: posted.append((url, data, headers)) or SimpleNamespace(status_code=201, text="", reason="Created", headers={}))
    monkeypatch.setenv("VAPID_PUBLIC_KEY", "BPublicKeyForTheTest")
    monkeypatch.setenv("VAPID_PRIVATE_KEY", raw_vapid_key())
    monkeypatch.setenv("VAPID_SUBJECT", "mailto:test@example.com")
    app = create_app(db_path=tmp_path / "real.db", seed_path=seed(tmp_path), google_client_id="test-client", google_verifier=fake_verifier)
    with TestClient(app, headers=ORIGIN, base_url="https://testserver") as a, TestClient(app, headers=ORIGIN, base_url="https://testserver") as b:
        assert b.get("/api/push/config").json() == {"public_key": "BPublicKeyForTheTest"}
        one = sign_in(a, 1)
        sign_in(b, 2)
        b.put("/api/profile", json={"display_name": "Student 2"})
        assert b.put("/api/push/subscription", json={"endpoint": "https://web.push.apple.com/phone", "keys": phone}).status_code == 200
        assert dm(a, {"id": b.get("/api/auth/me").json()["id"]}, "See you at 8?").status_code == 201
    [(url, body, headers)] = posted
    assert url == "https://web.push.apple.com/phone" and headers["Authorization"].startswith("vapid ")
    shown = json.loads(http_ece.decrypt(body, private_key=phone_key, auth_secret=auth, version="aes128gcm"))
    assert {k: shown[k] for k in ("title", "body", "url")} == {"title": "Student", "body": "See you at 8?", "url": "/inbox"}
    assert shown["badge"] == 1 and shown["tag"].startswith("conversation:") and one["id"]


# --- Signing in over an existing session (no sign-out first) ------------------

def test_signing_in_as_someone_else_drops_the_previous_accounts_device(api):
    client, db, *_ = api
    sign_in(client, 1)
    subscribe(client)
    assert google(client, sub="g-2", email=f"s2@{DOMAIN}", name="Student 2").status_code == 200  # no sign-out in between
    assert rows(db) == []


def test_signing_in_again_keeps_the_device_and_sign_out_still_removes_it(api):
    client, db, *_ = api
    sign_in(client, 1)
    subscribe(client)
    before = rows(db)[0]["session_hash"]
    assert google(client, sub="g-1", email=f"s1@{DOMAIN}", name="Student 1").status_code == 200
    after = rows(db)
    assert len(after) == 1 and after[0]["session_hash"] not in (None, before)
    client.post("/api/auth/logout")
    assert rows(db) == []


def test_endpoints_the_sender_would_read_differently_are_rejected(api):
    # The validator and the HTTP library must agree on the host: a backslash ends the host for
    # urllib3 but not for urlsplit, so these would POST to 169.254.169.254 / evil.example.
    client, *_ = api
    sign_in(client, 1)
    for bad in ("https://169.254.169.254\\.push.apple.com/latest", "https://evil.example\\.push.apple.com/x",
                "https://evil.example\t.push.apple.com/x", "https://fcm.googleapis.com/x\x00", "https://fcm.googleapis.com/x y",
                "https://fcm.googleapis.com/x\n", "https://fcm.googleapis.com/ü", "https://FCM.googleapis.com.\\@evil.example/x"):
        assert subscribe(client, {**SUB, "endpoint": bad}).status_code == 422, repr(bad)
    assert subscribe(client).status_code == 200


def test_allowed_endpoints_match_what_the_sender_parses():
    from urllib3.util import parse_url
    for url in ("https://fcm.googleapis.com/fcm/send/a:b-c_d", "https://web.push.apple.com/QL0x", "https://wns2-bl2p.notify.windows.com/w/?token=abc%2B"):
        assert push.allowed_endpoint(url) and parse_url(url).host == url.split("/")[2]
