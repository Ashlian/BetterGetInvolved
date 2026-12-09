"""Rutgers Student Affairs events, from studentaffairs.rutgers.edu's Drupal JSON:API.

The API is public but undocumented, so this module treats it as something that can break:
every request has a timeout, malformed items are skipped, and the caller keeps the last good copy
when a refresh fails. Always send filter[status]=1: without it, unpublished drafts sort first,
anonymous visitors can't see them, and the API answers with an empty page that looks broken.

The listings carry no structured location, cost, or category (the site's event types aren't
exposed through the API), so those are never guessed. The location is the event's own
"Location: ..." line when its description has one, and campus is set only when that line (or
else the description) names exactly one New Brunswick campus. Descriptions are cleaned to a small set of tags before
anyone renders them; a plain-text copy is kept for search and previews.
"""

from __future__ import annotations

import html
import json
import re
import urllib.parse
import urllib.request
from datetime import date, datetime

import nh3

from .live_events import CAMPUS_PLACES, USER_AGENT

BASE_URL = "https://studentaffairs.rutgers.edu"
API_URL = BASE_URL + "/jsonapi/node/event"
ATTRIBUTION_URL = BASE_URL + "/events"
SOURCE = "studentaffairs"
ID_PREFIX = "live-sa-"
CATEGORY = "Student Affairs"
PAGE_SIZE = 50
MAX_PAGES = 20
TIMEOUT = 20
DESCRIPTION_LIMIT = 4000

ALLOWED_TAGS = {"p", "br", "a", "ul", "ol", "li", "strong", "em", "b", "i"}
BLOCK_END = re.compile(r"(?i)<br\s*/?>|</(?:p|li|h[1-6]|div|ul|ol)>")
EMPTY_PARAGRAPH = re.compile(r"<p>(?:\s|&nbsp;|\xa0|<br\s*/?>)*</p>")
LOCATION_LINE = re.compile(r"(?im)^\s*(?:location|where|place)\s*:\s*(\S[^\n]{1,200})$")


def query_params(today: date) -> dict:
    return {
        "filter[status]": "1",
        "filter[up][condition][path]": "field_event_datetime_range.value",
        "filter[up][condition][operator]": ">=",
        "filter[up][condition][value]": today.isoformat(),
        "sort": "field_event_datetime_range.value",
        "include": "field_event_department,field_media.field_media_image",
        "page[limit]": str(PAGE_SIZE),
    }


def get_json(url, timeout=TIMEOUT):
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/vnd.api+json"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))


def clean_html(value):
    """Keep paragraphs, lists, emphasis and links; links open the original site in a new tab."""
    cleaned = nh3.clean(
        value or "",
        tags=ALLOWED_TAGS,
        attributes={"a": {"href"}},
        url_schemes={"http", "https", "mailto"},
        url_relative=("rewrite_with_base", BASE_URL + "/"),
        link_rel="noopener noreferrer nofollow",
        set_tag_attribute_values={"a": {"target": "_blank"}},
    )
    return EMPTY_PARAGRAPH.sub("", cleaned).strip()


def stated_location(description):
    """The place an event names on its own "Location: ..." line, if it has one."""
    match = LOCATION_LINE.search(description or "")
    return match.group(1).strip().rstrip(".").strip()[:160] if match else ""


def plain_text(value):
    text = nh3.clean(BLOCK_END.sub("\n", value or ""), tags=set())
    text = html.unescape(text).replace("\xa0", " ")
    lines = [re.sub(r"[ \t]+", " ", line).strip() for line in text.splitlines()]
    return "\n".join(line for line in lines if line)[:DESCRIPTION_LIMIT]


def absolute_url(uri):
    """field_link values can be external URLs or Drupal-internal paths; return https only."""
    uri = (uri or "").strip()
    if uri.startswith("internal:/"):
        uri = BASE_URL + uri[len("internal:"):]
    elif uri.startswith("/"):
        uri = BASE_URL + uri
    return uri if urllib.parse.urlsplit(uri).scheme == "https" else ""


def link_label(url, title):
    host = urllib.parse.urlsplit(url).netloc.lower().removeprefix("www.")
    service = {"instagram.com": "Instagram", "facebook.com": "Facebook", "x.com": "X", "twitter.com": "X", "tiktok.com": "TikTok",
               "youtube.com": "YouTube", "linktr.ee": "Linktree", "eventbrite.com": "Eventbrite", "docs.google.com": "Google Forms",
               "forms.gle": "Google Forms", "rutgers.campuslabs.com": "getINVOLVED"}.get(host)
    title = (title or "").strip() or "More info"
    return f"{title} on {service}" if service and service.lower() not in title.lower() else title


def infer_campus(text):
    found = {campus for campus, pattern in CAMPUS_PLACES if re.search(pattern, (text or "").lower())}
    return found.pop() if len(found) == 1 else ""


def normalize(item, included):
    """Map one JSON:API event node onto the app's event shape, marked as live."""
    attributes, relationships = item["attributes"], item.get("relationships") or {}
    when = attributes["field_event_datetime_range"]
    starts = datetime.fromisoformat(when["value"])
    ends = datetime.fromisoformat(when["end_value"]) if when.get("end_value") else None
    if ends and ends <= starts:
        ends = None
    departments = [included[ref["id"]]["attributes"]["name"].strip() for ref in ((relationships.get("field_event_department") or {}).get("data") or [])
                   if ref.get("id") in included and (included[ref["id"]]["attributes"].get("name") or "").strip()]
    raw_html = ((attributes.get("field_rich_text") or {}).get("value")) or ""
    description = plain_text(raw_html)
    location = stated_location(description)
    alias = ((attributes.get("path") or {}).get("alias")) or ""
    page = BASE_URL + alias if alias.startswith("/") else f"{BASE_URL}/node/{attributes['drupal_internal__nid']}"
    link = attributes.get("field_link") or {}
    more_url = absolute_url(link.get("uri"))
    image = None
    media = ((relationships.get("field_media") or {}).get("data")) or None
    media = media[0] if isinstance(media, list) and media else media
    if isinstance(media, dict) and media.get("id") in included:
        file_ref = ((included[media["id"]].get("relationships") or {}).get("field_media_image") or {}).get("data") or {}
        file_url = ((included.get(file_ref.get("id"), {}).get("attributes") or {}).get("uri") or {}).get("url") or ""
        image = absolute_url(file_url) or None
    return {
        "id": ID_PREFIX + str(int(attributes["drupal_internal__nid"])),
        "club_id": "",
        "club_name": " · ".join(departments) or "Rutgers Student Affairs",
        "departments": departments,
        "title": (attributes.get("title") or "Untitled event").strip(),
        "description": description,
        "description_html": clean_html(raw_html) if description else "",
        "starts_at": starts.isoformat(),
        "ends_at": ends.isoformat() if ends else None,
        "campus": infer_campus(location) or infer_campus(f"{attributes.get('title') or ''}\n{description}"),
        "location": location or "Location not listed",
        "category": CATEGORY,
        "cost": None,
        "beginner_friendly": False,
        "registration_url": "",
        "accessibility": "",
        "source_url": page,
        "more_info": {"url": more_url, "label": link_label(more_url, link.get("title"))} if more_url and more_url != page else None,
        "updated_at": attributes.get("changed") or starts.isoformat(),
        "status": "scheduled",
        "live": True,
        "source": SOURCE,
        "image_url": image,
    }


def fetch_upcoming(fetch=None, today=None):
    """Every upcoming published event, normalized. Raises on network or protocol errors."""
    fetch = fetch or get_json
    url = API_URL + "?" + urllib.parse.urlencode(query_params(today or date.today()))
    events, seen = [], set()
    for _ in range(MAX_PAGES):
        page = fetch(url)
        if "data" not in page:
            raise RuntimeError(f"Student Affairs API returned no data: {str(page.get('errors'))[:200]}")
        included = {entry["id"]: entry for entry in page.get("included") or [] if "id" in entry}
        for item in page["data"]:
            try:
                event = normalize(item, included)
            except (KeyError, TypeError, ValueError):
                continue
            if event["id"] not in seen:
                seen.add(event["id"])
                events.append(event)
        url = ((page.get("links") or {}).get("next") or {}).get("href")
        if not url:
            break
        if not url.startswith(API_URL):
            raise RuntimeError("Student Affairs API pointed pagination at another address")
    return events
