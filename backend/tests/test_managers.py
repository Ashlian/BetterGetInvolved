"""Club managers: found in club info, then added and removed by other managers by NetID."""

import json

import pytest
from fastapi.testclient import TestClient

from backend.app import create_app
from test_api import ORIGIN, club
from test_auth import DOMAIN, fake_verifier
from test_social import sign_in


def seed(tmp_path):
    chess = {**club("chess", "Chess Club"), "contact_email": f"S1@{DOMAIN}"}
    bio = {**club("bio", "Biology Society", category="Science"), "contact_email": "bio@gmail.com", "mission": f"Questions? Email our president at s3@{DOMAIN} or our advisor at advisor@rutgers.edu."}
    path = tmp_path / "seed.json"
    path.write_text(json.dumps({"clubs": [chess, bio, club("go", "Go Club")], "events": []}))
    return path


@pytest.fixture
def api(tmp_path):
    db = tmp_path / "managers.db"
    app = create_app(db_path=db, seed_path=seed(tmp_path), demo_mode=False, google_client_id="test-client", google_verifier=fake_verifier)
    with TestClient(app, headers=ORIGIN, base_url="https://testserver") as client:
        yield client, tmp_path, db


def managers(client, club_id):
    found = client.get(f"/api/officer/clubs/{club_id}/managers").json()
    return sorted(m["netid"] for m in found["managers"]), sorted(p["netid"] for p in found["pending"])


def test_scarletmail_addresses_in_club_info_become_managers_on_first_sign_in(api):
    client, _, _ = api
    assert sign_in(client, 1)["managed_club_ids"] == ["chess"]  # from the contact email, any letter case
    assert sign_in(client, 3)["managed_club_ids"] == ["bio"]  # from text in the club's mission
    assert sign_in(client, 2)["managed_club_ids"] == []  # gmail and rutgers.edu addresses aren't NetIDs


def test_managers_add_and_remove_each_other_by_netid(api):
    client, _, _ = api
    sign_in(client, 2)
    sign_in(client, 1)
    assert managers(client, "chess") == (["s1"], [])
    added = client.post("/api/officer/clubs/chess/managers", json={"netid": "@S2"})
    assert added.status_code == 201 and managers(client, "chess") == (["s1", "s2"], [])
    assert client.post("/api/officer/clubs/chess/managers", json={"netid": "s2"}).status_code == 409
    assert client.post("/api/officer/clubs/chess/managers", json={"netid": "not a netid!"}).status_code == 422
    # Someone without an account yet is a pending manager until they sign in.
    client.post("/api/officer/clubs/chess/managers", json={"netid": "s7"})
    assert managers(client, "chess") == (["s1", "s2"], ["s7"])
    assert sign_in(client, 7)["managed_club_ids"] == ["chess"]
    sign_in(client, 2)
    assert [n["kind"] for n in client.get("/api/inbox").json()["notifications"]] == ["manager_added"]
    # Any manager can remove another, and themselves.
    assert client.delete("/api/officer/clubs/chess/managers/s7").json()["removed_self"] is False
    left = client.delete("/api/officer/clubs/chess/managers/s2").json()
    assert left["removed_self"] is True
    assert client.get("/api/auth/me").json()["managed_club_ids"] == []
    assert client.get("/api/officer/clubs/chess/managers").status_code == 403


def test_only_a_clubs_managers_can_change_its_managers(api):
    client, _, _ = api
    sign_in(client, 3)  # manages bio, not chess
    assert client.get("/api/officer/clubs/chess/managers").status_code == 403
    assert client.post("/api/officer/clubs/chess/managers", json={"netid": "s3"}).status_code == 403
    assert client.delete("/api/officer/clubs/chess/managers/s1").status_code == 403
    sign_in(client, 4)  # manages nothing
    assert client.post("/api/officer/clubs/go/managers", json={"netid": "s4"}).status_code == 403
    client.post("/api/auth/logout")
    client.cookies.clear()
    assert client.get("/api/officer/clubs/chess/managers").status_code == 401


def test_a_removed_manager_is_not_added_back_on_restart(api):
    client, tmp_path, db = api
    sign_in(client, 2)
    sign_in(client, 1)
    client.post("/api/officer/clubs/chess/managers", json={"netid": "s2"})
    client.delete("/api/officer/clubs/chess/managers/s1")
    app = create_app(db_path=db, seed_path=seed(tmp_path), demo_mode=False, google_client_id="test-client", google_verifier=fake_verifier)
    with TestClient(app, headers=ORIGIN, base_url="https://testserver") as again:
        sign_in(again, 2)
        assert managers(again, "chess") == (["s2"], [])
