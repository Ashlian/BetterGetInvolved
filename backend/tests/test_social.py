"""NetIDs, profile pages by NetID, friends, friends' follows, and group chats."""

import json
import sqlite3

import pytest
from fastapi.testclient import TestClient

from backend import messaging
from backend.app import create_app
from test_api import ORIGIN, club
from test_auth import DOMAIN, fake_verifier, google


def sign_in(client, n):
    """Act as student n. Each student signs in once per test, then their session is reused, so long
    tests stay under the sign-in rate limit."""
    sessions = client.__dict__.setdefault("sessions", {})
    client.cookies.clear()
    if n in sessions:
        client.cookies.set("bgi_session", sessions[n])
        return client.get("/api/auth/me").json()
    response = google(client, sub=f"g-{n}", email=f"s{n}@{DOMAIN}", name=f"Student {n}")
    assert response.status_code == 200, response.text
    sessions[n] = client.cookies.get("bgi_session")
    return response.json()


@pytest.fixture
def api(tmp_path):
    path = tmp_path / "seed.json"
    path.write_text(json.dumps({"clubs": [club("chess", "Chess Club"), club("bio", "Biology Society", category="Science")], "events": []}))
    db = tmp_path / "social.db"
    app = create_app(db_path=db, seed_path=path, google_client_id="test-client", google_verifier=fake_verifier)
    with TestClient(app, headers=ORIGIN, base_url="https://testserver") as client:
        yield client, db


def test_every_account_gets_its_netid(api):
    client, db = api
    me = sign_in(client, 1)
    assert me["netid"] == "s1"
    assert client.get("/api/auth/me").json()["netid"] == "s1"
    with sqlite3.connect(db) as conn:
        conn.execute("UPDATE users SET netid=NULL")
    # Accounts made before NetIDs get theirs on the next start.
    client.app.state.store.migrate()
    assert client.get("/api/auth/me").json()["netid"] == "s1"


def test_private_profiles_open_by_netid_with_only_the_name(api):
    client, _ = api
    sign_in(client, 1)
    client.put("/api/profile", json={"bio": "secret bio", "goals": "secret goals", "interests": ["Gaming"]})
    client.post("/api/clubs/chess/follow")
    sign_in(client, 2)
    page = client.get("/api/users/S1").json()
    assert (page["netid"], page["display_name"], page["shared"], page["relation"]) == ("s1", "Student", False, "none")
    assert page["bio"] == "" and page["interests"] == [] and page["following"] is None and page["posts"] == []
    assert "secret" not in json.dumps(page) and "email" not in page
    assert client.get("/api/users/nobody99").status_code == 404
    client.post("/api/auth/logout")
    assert client.get("/api/users/s1").status_code == 401


def test_friend_requests_accept_decline_and_privacy(api):
    client, _ = api
    one = sign_in(client, 1)
    client.put("/api/profile", json={"bio": "private bio", "message_access": "none"})
    client.post("/api/clubs/chess/follow")
    sign_in(client, 2)
    assert client.put("/api/friends/s2").status_code == 422
    assert client.put("/api/friends/nobody99").status_code == 404
    assert client.put("/api/friends/s1").json() == {"relation": "outgoing"}
    assert client.put("/api/friends/s1").json() == {"relation": "outgoing"}  # asking twice changes nothing
    assert client.get("/api/users/s1").json()["shared"] is False  # not friends yet
    assert client.post("/api/conversations/direct", json={"user_id": "s1", "body": "hi"}).status_code == 403
    sign_in(client, 1)
    assert [n["kind"] for n in client.get("/api/inbox").json()["notifications"]] == ["friend_request"]
    assert [f["netid"] for f in client.get("/api/friends").json()["incoming"]] == ["s2"]
    assert client.put("/api/friends/s2").json() == {"relation": "friends"}  # accepting
    sign_in(client, 2)
    assert [n["kind"] for n in client.get("/api/inbox").json()["notifications"]] == ["friend_accepted"]
    page = client.get("/api/users/s1").json()
    assert page["relation"] == "friends" and page["shared"] and page["bio"] == "private bio"
    assert [c["id"] for c in page["following"]] == ["chess"]
    # Friends can always message each other, even with new messages turned off.
    assert client.post("/api/conversations/direct", json={"user_id": "s1", "body": "hi"}).status_code == 201
    assert client.delete("/api/friends/s1").json() == {"relation": "none"}
    assert client.get("/api/users/s1").json()["following"] is None
    assert one["id"]


def test_friends_following_feed(api):
    client, _ = api
    sign_in(client, 1)
    client.post("/api/clubs/chess/follow")
    sign_in(client, 2)
    client.post("/api/clubs/chess/follow")
    client.post("/api/clubs/bio/follow")
    sign_in(client, 3)
    client.post("/api/clubs/bio/follow")
    for n in (1, 2):
        client.put(f"/api/friends/s{n}")
    for n in (1, 2):
        sign_in(client, n)
        client.put("/api/friends/s3")
    sign_in(client, 3)
    feed = client.get("/api/friends/following").json()
    assert {item["club"]["id"]: sorted(f["netid"] for f in item["friends"]) for item in feed} == {"chess": ["s1", "s2"], "bio": ["s2"]}
    assert {item["club"]["id"]: item["following"] for item in feed} == {"chess": False, "bio": True}
    sign_in(client, 4)  # a stranger sees none of it
    assert client.get("/api/friends/following").json() == []


def test_blocking_ends_a_friendship_and_stops_requests(api):
    client, _ = api
    sign_in(client, 1)
    two = sign_in(client, 2)
    client.put("/api/friends/s1")
    sign_in(client, 1)
    client.put("/api/friends/s2")
    client.put(f"/api/users/{two['id']}/block")
    assert client.get("/api/friends").json()["friends"] == []
    sign_in(client, 2)
    assert client.put("/api/friends/s1").status_code == 403


def befriend(client, a, b):
    """Student a asks b, and b accepts. Leaves b signed in."""
    sign_in(client, b)  # both accounts must exist first
    sign_in(client, a)
    client.put(f"/api/friends/s{b}")
    sign_in(client, b)
    assert client.put(f"/api/friends/s{a}").json() == {"relation": "friends"}


def test_group_chats(api):
    client, _ = api
    for n in (1, 2, 3, 4):
        sign_in(client, n)
    befriend(client, 5, 1)
    befriend(client, 5, 2)
    befriend(client, 1, 3)
    sign_in(client, 5)
    # A stranger can't be added until they're a friend or have messaged you.
    refused = client.post("/api/conversations/group", json={"members": ["s1", "s4"], "body": "hi"})
    assert refused.status_code == 403 and "once you're friends or they've messaged you" in refused.json()["detail"]
    sign_in(client, 4)
    client.post("/api/conversations/direct", json={"user_id": "s5", "body": "hello"})
    sign_in(client, 5)
    assert client.post("/api/conversations/group", json={"members": ["s1", "s4"], "body": "hi"}).status_code == 201
    assert client.post("/api/conversations/group", json={"members": ["s1"], "body": "hi"}).status_code == 422
    assert client.post("/api/conversations/group", json={"members": ["s1", "nobody99"], "body": "hi"}).status_code == 404
    started = client.post("/api/conversations/group", json={"members": ["s1", "S2", "s1"], "name": "Chess crew", "body": "Who's in?"})
    assert started.status_code == 201, started.text
    group = started.json()
    assert group["kind"] == "group" and group["title"] == "Chess crew" and sorted(m["netid"] for m in group["members"]) == ["s1", "s2", "s5"]
    cid = group["id"]
    sign_in(client, 3)
    assert client.get(f"/api/conversations/{cid}").status_code == 404  # not a member
    sign_in(client, 1)
    assert client.get("/api/inbox/unread").json()["messages"] == 2  # this group and the earlier one with s4
    assert client.post(f"/api/conversations/{cid}/messages", json={"body": "Me!"}).status_code == 201
    added = client.post(f"/api/conversations/{cid}/members", json={"members": ["s3"]}).json()
    assert len(added["members"]) == 4
    sign_in(client, 3)
    assert client.get("/api/inbox/unread").json()["messages"] == 0  # earlier messages aren't unread for a newcomer
    assert [m["body"] for m in client.get(f"/api/conversations/{cid}").json()["messages"]] == ["Who's in?", "Me!"]
    sign_in(client, 2)
    assert client.get("/api/inbox/unread").json()["messages"] == 2
    renamed = client.put(f"/api/conversations/{cid}/name", json={"name": ""}).json()
    assert renamed["name"] is None and "Student" in renamed["title"]
    assert client.post(f"/api/conversations/{cid}/leave").status_code == 200
    assert client.get(f"/api/conversations/{cid}").status_code == 404
    sign_in(client, 5)
    assert len(client.get(f"/api/conversations/{cid}").json()["members"]) == 3


def test_groups_respect_message_settings_and_blocks(api):
    client, _ = api
    sign_in(client, 1)
    client.put("/api/profile", json={"message_access": "none"})
    befriend(client, 3, 2)
    sign_in(client, 3)
    assert client.post("/api/conversations/group", json={"members": ["s1", "s2"], "body": "hi"}).status_code == 403
    # Naming the same person twice is still one other person, which isn't a group.
    assert client.post("/api/conversations/group", json={"members": ["s2", "s2"], "body": "hi"}).status_code == 422
    two = client.get("/api/users/s2").json()
    sign_in(client, 2)
    client.put(f"/api/users/{client.get('/api/users/s3').json()['id']}/block")
    sign_in(client, 3)
    assert client.post("/api/conversations/group", json={"members": ["s1", "s2"], "body": "hi"}).status_code == 403
    assert two["netid"] == "s2" and two["relation"] == "friends"


def test_group_size_limit(api, monkeypatch):
    client, _ = api
    for n in range(1, 4):
        befriend(client, 9, n)
    monkeypatch.setattr(messaging, "GROUP_MAX", 3)
    sign_in(client, 9)
    cid = client.post("/api/conversations/group", json={"members": ["s1", "s2"], "body": "hi"}).json()["id"]
    assert client.post(f"/api/conversations/{cid}/members", json={"members": ["s3"]}).status_code == 409


def test_an_old_sqlite_database_gains_group_chats(tmp_path):
    db = tmp_path / "old.db"
    with sqlite3.connect(db) as conn:
        conn.execute("CREATE TABLE conversations(id TEXT PRIMARY KEY, kind TEXT NOT NULL CHECK(kind IN ('direct','club')), club_id TEXT, starter_id TEXT NOT NULL, other_id TEXT, pair_key TEXT NOT NULL UNIQUE, created_at TEXT NOT NULL, last_message_at TEXT NOT NULL)")
        conn.execute("INSERT INTO conversations VALUES ('c1','direct',NULL,'a','b','direct:a:b','2026-01-01','2026-01-01')")
    seed = tmp_path / "seed.json"
    seed.write_text(json.dumps({"clubs": [club("chess", "Chess Club")], "events": []}))
    app = create_app(db_path=db, seed_path=seed, google_client_id="test-client", google_verifier=fake_verifier)
    with TestClient(app, headers=ORIGIN, base_url="https://testserver"):
        pass
    with sqlite3.connect(db) as conn:
        assert "'group'" in conn.execute("SELECT sql FROM sqlite_master WHERE name='conversations'").fetchone()[0]
        assert conn.execute("SELECT id,name FROM conversations").fetchall() == [("c1", None)]


def test_adding_people_to_a_direct_message_starts_a_new_group(api):
    client, _ = api
    sign_in(client, 2)
    befriend(client, 1, 3)
    sign_in(client, 1)
    dm = client.post("/api/conversations/direct", json={"user_id": "s2", "body": "hey"}).json()
    # Until s2 replies, they can't be pulled into a group either.
    assert client.post("/api/conversations/group", json={"members": ["s2", "s3"]}).status_code == 403
    sign_in(client, 2)
    client.post(f"/api/conversations/{dm['id']}/messages", json={"body": "hi back"})
    sign_in(client, 1)
    group = client.post("/api/conversations/group", json={"members": ["s2", "s3"]})
    assert group.status_code == 201, group.text
    group = group.json()
    assert group["id"] != dm["id"] and group["messages"] == [] and sorted(m["netid"] for m in group["members"]) == ["s1", "s2", "s3"]
    # The direct message is untouched, and adding more people later adds them to the same group.
    assert [m["body"] for m in client.get(f"/api/conversations/{dm['id']}").json()["messages"]] == ["hey", "hi back"]
    befriend(client, 1, 4)
    sign_in(client, 1)
    assert len(client.post(f"/api/conversations/{group['id']}/members", json={"members": ["s4"]}).json()["members"]) == 4
    assert len(client.get("/api/inbox").json()["conversations"]) == 2



def test_profile_summary_counts_friends_and_new_requests(api):
    api, _ = api
    befriend(api, 1, 2)
    sign_in(api, 3)
    api.put("/api/friends/s2")  # a request student 2 hasn't answered
    sign_in(api, 2)
    stats = api.get("/api/profile/summary").json()["stats"]
    assert (stats["friends"], stats["friend_requests"]) == (1, 1)
    sign_in(api, 3)
    stats = api.get("/api/profile/summary").json()["stats"]
    assert (stats["friends"], stats["friend_requests"]) == (0, 0)  # an outgoing request isn't counted
