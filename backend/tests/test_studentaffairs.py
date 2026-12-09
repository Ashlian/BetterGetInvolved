"""Rutgers Student Affairs events (Drupal JSON:API) with stand-in responses; never touches the network."""

from datetime import date
from urllib.parse import parse_qs, urlsplit

import pytest

from backend import live_events, studentaffairs_events as sa
from test_api import api, login, raw_live  # noqa: F401  (api is a fixture)

DEPT = {"type": "taxonomy_term--department", "id": "d-rec", "attributes": {"name": "Recreation"}}
DEPT2 = {"type": "taxonomy_term--department", "id": "d-health", "attributes": {"name": "Student Health"}}
MEDIA = {"type": "media--image", "id": "m-1", "attributes": {}, "relationships": {"field_media_image": {"data": {"type": "file--file", "id": "f-1"}}}}
FILE = {"type": "file--file", "id": "f-1", "attributes": {"uri": {"url": "/sites/default/files/yoga.png"}}}


def node(nid, title, start, end=None, html="", alias=None, link=None, departments=("d-rec",), media=None):
    return {"type": "node--event", "id": f"uuid-{nid}", "attributes": {
        "drupal_internal__nid": nid, "title": title, "changed": "2030-01-01T12:00:00+00:00",
        "field_event_datetime_range": {"value": start, "end_value": end},
        "field_rich_text": {"value": html, "format": "full_html"} if html else None,
        "path": {"alias": alias if alias is not None else f"/event/{nid}"}, "field_link": link, "field_location_plain": None,
    }, "relationships": {
        "field_event_department": {"data": [{"type": "taxonomy_term--department", "id": d} for d in departments]},
        "field_media": {"data": {"type": "media--image", "id": media} if media else None},
    }}


YOGA_HTML = ('<p onclick="steal()">Unwind with <span style="color:red">yoga</span>.</p><p>&nbsp;</p>'
             '<p>Location: Werblin Recreation Center, Busch.</p>'
             '<p>Register <a href="https://services.rec.rutgers.edu/p/1" onclick="x()">here</a>, '
             'not <a href="javascript:alert(1)">there</a>. <a href="/event/other">Related</a></p><script>alert(1)</script>')


def test_fetch_follows_pages_and_normalizes():
    pages = [
        {"data": [node(1, "Twilight Yoga", "2030-01-10T17:00:00-05:00", "2030-01-10T18:00:00-05:00", YOGA_HTML,
                       link={"uri": "https://www.instagram.com/p/abc/", "title": "More Info"}, departments=("d-rec", "d-health"), media="m-1")],
         "included": [DEPT, DEPT2, MEDIA, FILE],
         "links": {"next": {"href": sa.API_URL + "?page%5Boffset%5D=50"}}},
        {"data": [node(2, "Job Fair", "2030-01-11T11:00:00-05:00", html="<p>Meet employers.</p>"),
                  {"type": "node--event", "id": "broken", "attributes": {"title": "No dates"}},
                  node(1, "Twilight Yoga (repeat)", "2030-01-10T17:00:00-05:00")],
         "included": [DEPT], "links": {}},
    ]
    urls = []
    def fetch(url):
        urls.append(url)
        return pages[len(urls) - 1]
    events = sa.fetch_upcoming(fetch, today=date(2030, 1, 1))
    first = parse_qs(urlsplit(urls[0]).query)
    # Without filter[status]=1 the API answers anonymous visitors with an empty page.
    assert first["filter[status]"] == ["1"] and first["filter[up][condition][value]"] == ["2030-01-01"]
    assert first["sort"] == ["field_event_datetime_range.value"] and "field_event_department" in first["include"][0]
    assert len(urls) == 2 and urls[1].endswith("page%5Boffset%5D=50")
    assert [e["id"] for e in events] == ["live-sa-1", "live-sa-2"]  # broken item skipped, repeat de-duplicated
    yoga = events[0]
    assert yoga["source"] == "studentaffairs" and yoga["live"] and yoga["category"] == "Student Affairs"
    assert yoga["club_name"] == "Recreation · Student Health" and yoga["departments"] == ["Recreation", "Student Health"]
    assert yoga["source_url"] == "https://studentaffairs.rutgers.edu/event/1"
    assert yoga["more_info"] == {"url": "https://www.instagram.com/p/abc/", "label": "More Info on Instagram"}
    assert yoga["image_url"] == "https://studentaffairs.rutgers.edu/sites/default/files/yoga.png"
    assert yoga["location"] == "Werblin Recreation Center, Busch" and yoga["campus"] == "Busch"
    assert yoga["ends_at"] == "2030-01-10T18:00:00-05:00" and yoga["cost"] is None
    assert yoga["description"].startswith("Unwind with yoga.\nLocation: Werblin") and "<" not in yoga["description"]
    clean = yoga["description_html"]
    for bad in ("onclick", "<script", "javascript:", "style=", "<span", "&nbsp;"):
        assert bad not in clean, bad
    assert '<a href="https://services.rec.rutgers.edu/p/1" target="_blank" rel="noopener noreferrer nofollow">here</a>' in clean
    assert 'href="https://studentaffairs.rutgers.edu/event/other"' in clean  # relative links point back to Rutgers
    job = events[1]
    assert job["location"] == "Location not listed" and job["campus"] == "" and job["more_info"] is None and job["image_url"] is None


@pytest.mark.parametrize("uri, expected", [
    ("internal:/events/winter", "https://studentaffairs.rutgers.edu/events/winter"),
    ("entity:node/12", ""),
    ("http://insecure.example/x", ""),
    ("javascript:alert(1)", ""),
])
def test_more_info_links_are_https_only(uri, expected):
    assert sa.absolute_url(uri) == expected


def test_campus_needs_exactly_one_named_campus():
    assert sa.infer_campus("Livingston Student Center") == "Livingston"
    assert sa.infer_campus("Buses run between Busch and Livingston") == ""
    assert sa.infer_campus("Bush Student Center Cove") == ""  # a misspelling is not a guess


def test_error_pages_raise_and_foreign_pagination_is_refused():
    with pytest.raises(RuntimeError):
        sa.fetch_upcoming(lambda url: {"errors": [{"detail": "boom"}]})
    with pytest.raises(RuntimeError):
        sa.fetch_upcoming(lambda url: {"data": [], "links": {"next": {"href": "https://evil.example/jsonapi"}}})


def test_sources_merge_filter_dedupe_and_fail_independently(api, monkeypatch):
    client, _ = api
    shared = "2030-01-10T17:00:00-05:00"
    monkeypatch.setattr(live_events, "fetch_upcoming", lambda: [live_events.normalize(raw_live("g1", "Twilight Yoga", shared, category="Recreation", location="Werblin Rec Center")),
                                                               live_events.normalize(raw_live("g2", "Club Fair", "2030-01-12T12:00:00-05:00"))])
    sa_events = [sa.normalize(node(7, "Twilight Yoga", shared, html="<p>Stretch and unwind.</p>", link={"uri": "https://www.instagram.com/p/y/", "title": ""}), {"d-rec": DEPT}),
                 sa.normalize(node(8, "Flu Shots", "2030-01-11T10:00:00-05:00", html="<p>Free vaccines.</p>", departments=("d-health",)), {"d-health": DEPT2})]
    monkeypatch.setattr(sa, "fetch_upcoming", lambda: sa_events)
    client.app.state.sync_live_events()
    listed = client.get("/api/live/events").json()
    # The same listing from both feeds appears once, as the copy with a description.
    assert [e["id"] for e in listed] == ["live-sa-7", "live-sa-8", "live-g2"]
    assert listed[0]["more_info"]["label"] == "More info on Instagram"
    assert [e["id"] for e in client.get("/api/live/events", params={"source": "studentaffairs"}).json()] == ["live-sa-7", "live-sa-8"]
    assert [e["id"] for e in client.get("/api/live/events", params={"source": "scarletsync"}).json()] == ["live-g2"]
    assert [e["id"] for e in client.get("/api/live/events", params={"department": "student health"}).json()] == ["live-sa-8"]
    assert [e["id"] for e in client.get("/api/live/events", params={"category": "Student Affairs"}).json()] == ["live-sa-7", "live-sa-8"]
    assert [e["id"] for e in client.get("/api/live/events", params={"q": "vaccines"}).json()] == ["live-sa-8"]  # descriptions are searchable
    status = client.get("/api/live/status").json()
    assert status["count"] == 3 and status["error"] is None and {s["id"] for s in status["sources"]} == {"scarletsync", "studentaffairs"}
    assert all(s["synced_at"] for s in status["sources"])
    detail = client.get("/api/events/live-sa-7").json()
    assert detail["description_html"] == "<p>Stretch and unwind.</p>"
    assert "SUMMARY:Twilight Yoga" in client.get("/api/events/live-sa-7/calendar").text
    login(client)
    assert client.post("/api/events/live-sa-8/save").json() == {"saved": True}
    assert client.post("/api/events/live-sa-8/rsvp", json={"status": "going"}).status_code == 409
    # Student Affairs going down keeps its last good copy and reports the error; getINVOLVED is untouched.
    monkeypatch.setattr(sa, "fetch_upcoming", lambda: (_ for _ in ()).throw(TimeoutError("timed out")))
    client.app.state.sync_live_events()
    status = client.get("/api/live/status").json()
    by_id = {s["id"]: s for s in status["sources"]}
    assert by_id["studentaffairs"]["error"].startswith("TimeoutError") and by_id["scarletsync"]["error"] is None
    assert status["error"].startswith("TimeoutError")
    assert [e["id"] for e in client.get("/api/live/events").json()] == ["live-sa-7", "live-sa-8", "live-g2"]
    assert "live-sa-8" in client.get("/api/saved").json()["event_ids"]
