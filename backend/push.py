"""Phone push notifications (Web Push) for the installable app.

Each device that turns notifications on stores one subscription here. Pushes are queued while a
request runs and sent by the HTTP middleware once the request has succeeded, so a rolled-back
write never notifies anyone. This module never imports `messaging`; what it needs from there
is passed in.
"""

from __future__ import annotations

import json
import logging
import os
import re
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from contextvars import ContextVar
from datetime import datetime, timezone
from urllib.parse import urlsplit

from typing import Literal

from fastapi import Depends, HTTPException, Path, Request
from pydantic import BaseModel, ConfigDict, Field, field_validator

PUSH_SCHEMA = """
CREATE TABLE IF NOT EXISTS push_subscriptions(endpoint TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE, session_hash TEXT, p256dh TEXT NOT NULL, auth TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS push_subscriptions_user_idx ON push_subscriptions(user_id,created_at);
CREATE TABLE IF NOT EXISTS push_mutes(user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE, target_kind TEXT NOT NULL CHECK(target_kind IN ('category','club','conversation','post')), target_id TEXT NOT NULL, created_at TEXT NOT NULL, PRIMARY KEY(user_id,target_kind,target_id));
"""

# The server POSTs to every stored endpoint, so only the browsers' own push services are allowed.
PUSH_HOSTS = ("fcm.googleapis.com", "web.push.apple.com", "updates.push.services.mozilla.com")
PUSH_HOST_SUFFIXES = (".push.apple.com", ".notify.windows.com")
MAX_SUBSCRIPTIONS = 10
ENDPOINT_MAX = 1024
KEY_PATTERN = r"^[A-Za-z0-9_-]+={0,2}$"
# A plain https URL: lowercase host labels, no port or user, and a path of printable ASCII
# without backslashes or spaces (characters URL parsers disagree about).
ENDPOINT_PATTERN = re.compile(r"https://([a-z0-9-]+(?:\.[a-z0-9-]+)+)(?:[/?][!-\[\]-~]*)?")
CHUNK = 80
SEND_WORKERS = 8
GONE = (404, 410)
log = logging.getLogger(__name__)

# Pushes queued by the current request: (user ids, payload, mute keys). The middleware sets a list
# for each request; outside a request (scripts, tests calling notify() directly) it stays None.
pending: ContextVar[list | None] = ContextVar("push_pending", default=None)


def now_iso():
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


CATEGORIES = ("messages", "announcements", "events", "forums", "friends", "management")
CATEGORY_OF = {
    "announcement": "announcements",
    "event_new": "events", "event_changed": "events", "event_cancelled": "events", "event_back": "events",
    "comment": "forums", "reply": "forums",
    "friend_request": "friends", "friend_accepted": "friends",
    "manager_added": "management",
}
TITLE = "KnightLyfe"
TEXT_MAX = 120
PREVIEW_MAX = 100
# Matches the Inbox wording in components/inbox.tsx.
NOTICE = {
    "comment": "{actor} commented on your post",
    "reply": "{actor} replied in a discussion you joined",
    "announcement": "{club} posted an announcement",
    "event_new": "{club} added an event",
    "event_changed": "The time or place changed for an event on your list",
    "event_cancelled": "An event on your list was cancelled",
    "event_back": "A cancelled event on your list is back on",
    "friend_request": "{actor} sent you a friend request",
    "friend_accepted": "{actor} accepted your friend request",
    "manager_added": "{actor} made you a manager of {club}",
}


def name_or_someone(name):
    return (name or "").strip() or "Someone"


def cut(text, limit=TEXT_MAX):
    return text if len(text) <= limit else text[:limit - 1] + "…"


def preview(text):
    flat = " ".join(text.split())
    return flat if len(flat) <= PREVIEW_MAX else flat[:PREVIEW_MAX] + "…"


def user_row(conn, user_id):
    return conn.execute("SELECT display_name,netid FROM users WHERE id=?", (user_id,)).fetchone() if user_id else None


def club_name(conn, club_id):
    row = conn.execute("SELECT payload FROM clubs WHERE id=?", (club_id,)).fetchone() if club_id else None
    return name_or_someone(json.loads(row["payload"]).get("name") if row else None)


def payload(title, body, url, tag):
    return {"title": cut(title), "body": cut(body), "url": url, "tag": tag}


def notification_payload(conn, kind, *, actor_id=None, club_id=None, post_id=None, event_id=None):
    actor = user_row(conn, actor_id)
    text = NOTICE.get(kind, "You have a new notification")
    body = text.format(actor=name_or_someone(actor["display_name"] if actor else None), club=club_name(conn, club_id) if "{club}" in text else "")
    if kind in ("comment", "reply", "announcement") and post_id:
        url = f"/forums/{post_id}"
    elif kind.startswith("event_") and event_id:
        url = f"/events/{event_id}"
    elif kind in ("friend_request", "friend_accepted") and actor and actor["netid"]:
        url = f"/u/{actor['netid']}"
    elif kind == "manager_added" and club_id:
        url = f"/clubs/{club_id}"
    else:
        url = "/inbox"
    return payload(TITLE, body, url, f"{kind}:{post_id or event_id or club_id or actor_id}")


def notification_mutes(kind, *, club_id=None, post_id=None):
    mutes = [("category", CATEGORY_OF[kind])] if kind in CATEGORY_OF else []
    # A club mute covers what the club sends to followers, not changes to events a student saved.
    if kind in ("announcement", "event_new") and club_id:
        mutes.append(("club", club_id))
    if kind in ("comment", "reply") and post_id:
        mutes.append(("post", post_id))
    return mutes


def message_payload(conn, conversation, author_id, as_club, body):
    author = user_row(conn, author_id)
    author_name, text = name_or_someone(author["display_name"] if author else None), preview(body)
    if conversation["kind"] == "direct":
        title, body = author_name, text
    elif conversation["kind"] == "group":
        title, body = (conversation["name"] or "").strip() or "Group chat", f"{author_name}: {text}"
    else:
        title, body = club_name(conn, conversation["club_id"]), text if as_club else f"{author_name}: {text}"
    return payload(title, body, "/inbox", f"conversation:{conversation['id']}")


def message_mutes(conversation):
    return [("category", "messages"), ("conversation", conversation["id"])]


def queue(user_ids, payload, mutes):
    """Send `payload` to these users after the request succeeds, unless they muted any key in `mutes`."""
    items = pending.get()
    if items is not None:
        items.append((list(user_ids), payload, list(mutes)))


def chunks(values, size=CHUNK):
    values = list(values)
    return [values[start:start + size] for start in range(0, len(values), size)]


def unmuted(conn, user_ids, mutes):
    keys = [(kind, str(target)) for kind, target in mutes if target is not None]
    users = sorted(set(user_ids))
    if not keys or not users:
        return users
    muted = set()
    match = " OR ".join(["(target_kind=? AND target_id=?)"] * len(keys))
    flat = [value for key in keys for value in key]
    for chunk in chunks(users):
        sql = f"SELECT DISTINCT user_id FROM push_mutes WHERE user_id IN ({','.join('?' * len(chunk))}) AND ({match})"
        muted |= {r[0] for r in conn.execute(sql, (*chunk, *flat))}
    return [u for u in users if u not in muted]


def deliver(store, items, sender, unread_total=None):
    """Send queued pushes. Never raises: a push failure must not fail the student's request.
    With `unread_total(conn, user_id)`, each push carries the recipient's unread count for the app icon."""
    try:
        with store.connect() as conn:
            payloads = defaultdict(list)
            for user_ids, payload, mutes in items:
                for user_id in unmuted(conn, user_ids, mutes):
                    payloads[user_id].append(payload)
            subscriptions = []
            for chunk in chunks(payloads):
                subscriptions += conn.execute(f"SELECT endpoint,user_id,p256dh,auth FROM push_subscriptions WHERE user_id IN ({','.join('?' * len(chunk))})", chunk).fetchall()
            # Once per recipient who has a device, after this request's writes have committed.
            badge = {user_id: unread_total(conn, user_id) for user_id in {row["user_id"] for row in subscriptions}} if unread_total else {}
        jobs = [({"endpoint": row["endpoint"], "keys": {"p256dh": row["p256dh"], "auth": row["auth"]}}, json.dumps({**payload, "badge": badge[row["user_id"]]} if unread_total else payload))
                for row in subscriptions for payload in payloads[row["user_id"]]]
        if not jobs:
            return

        def send(job):
            try:
                return job[0]["endpoint"], sender(*job)
            except Exception as exc:
                log.warning("Push to %s failed: %s", urlsplit(job[0]["endpoint"]).hostname, exc)
                return job[0]["endpoint"], None

        with ThreadPoolExecutor(max_workers=min(SEND_WORKERS, len(jobs))) as pool:
            results = list(pool.map(send, jobs))
        for endpoint, status in results:
            if status is not None and status not in GONE and status >= 400:
                log.warning("Push to %s returned %s", urlsplit(endpoint).hostname, status)
        gone = sorted({endpoint for endpoint, status in results if status in GONE})
        if gone:
            with store.connect() as conn:
                for chunk in chunks(gone):
                    conn.execute(f"DELETE FROM push_subscriptions WHERE endpoint IN ({','.join('?' * len(chunk))})", chunk)
    except Exception:
        log.warning("Push delivery failed", exc_info=True)


def webpush_sender(private_key, subject):
    """A sender for `deliver`: encrypts and signs one message and returns the push service's status.
    `private_key` is the raw base64url key that `npx web-push generate-vapid-keys` prints."""
    from py_vapid import Vapid
    from pywebpush import WebPushException, webpush

    vapid = Vapid.from_string(private_key.strip())

    def send(subscription, data):
        try:
            response = webpush(subscription_info=subscription, data=data, vapid_private_key=vapid,
                               vapid_claims={"sub": subject}, ttl=86400, timeout=5)
            return response.status_code
        except WebPushException as exc:
            return exc.response.status_code if exc.response is not None else 0
    return send


def sender_from_env():
    """The real sender when all three VAPID settings are present, otherwise None (nothing is sent)."""
    public, private, subject = (os.getenv(name, "").strip() for name in ("VAPID_PUBLIC_KEY", "VAPID_PRIVATE_KEY", "VAPID_SUBJECT"))
    if not (public and private and subject):
        return None
    try:
        return webpush_sender(private, subject)
    except Exception as exc:
        # A bad key turns push off; it must not take the whole API down.
        log.error("VAPID_PRIVATE_KEY can't be read, so push notifications are off: %s", type(exc).__name__)
        return None


def allowed_endpoint(url: str) -> bool:
    """True only for a browser push service. The server POSTs here, so this guards against SSRF."""
    if not isinstance(url, str) or len(url) > ENDPOINT_MAX:
        return False
    match = ENDPOINT_PATTERN.fullmatch(url)
    if not match:
        return False
    host = match.group(1)
    if not (host in PUSH_HOSTS or host.endswith(PUSH_HOST_SUFFIXES)):
        return False
    # The HTTP library that sends the push must see the same host.
    from urllib3.util import parse_url
    try:
        return parse_url(url).host == host and urlsplit(url).hostname == host
    except Exception:
        return False


class SubscriptionKeys(BaseModel):
    model_config = ConfigDict(extra="ignore")
    p256dh: str = Field(min_length=1, max_length=128, pattern=KEY_PATTERN)
    auth: str = Field(min_length=1, max_length=128, pattern=KEY_PATTERN)


class Subscription(BaseModel):
    # Browsers send expirationTime too; it isn't used.
    model_config = ConfigDict(extra="ignore")
    endpoint: str = Field(max_length=ENDPOINT_MAX)
    keys: SubscriptionKeys

    @field_validator("endpoint")
    @classmethod
    def push_service(cls, value):
        if not allowed_endpoint(value):
            raise ValueError("Use a browser push service address")
        return value


class CategorySwitch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool


MuteKind = Literal["club", "conversation", "post"]
MUTE_KINDS = ("club", "conversation", "post")
TARGET_MAX = 200


def preferences(conn, user_id):
    rows = conn.execute("SELECT target_kind,target_id FROM push_mutes WHERE user_id=? ORDER BY created_at,target_id", (user_id,)).fetchall()
    off = {r["target_id"] for r in rows if r["target_kind"] == "category"}
    return {"categories": {name: name not in off for name in CATEGORIES},
            "muted": {kind: [r["target_id"] for r in rows if r["target_kind"] == kind] for kind in MUTE_KINDS}}


def add_mute(conn, user_id, kind, target_id):
    conn.execute("INSERT INTO push_mutes(user_id,target_kind,target_id,created_at) VALUES (?,?,?,?) ON CONFLICT DO NOTHING", (user_id, kind, target_id, now_iso()))


def remove_mute(conn, user_id, kind, target_id):
    conn.execute("DELETE FROM push_mutes WHERE user_id=? AND target_kind=? AND target_id=?", (user_id, kind, target_id))


class Unsubscribe(BaseModel):
    model_config = ConfigDict(extra="ignore")
    endpoint: str = Field(min_length=1, max_length=ENDPOINT_MAX)


def register(app, store, current_user, session_hash, public_key, participant):
    @app.get("/api/push/config")
    def push_config():
        return {"public_key": public_key}

    @app.put("/api/push/subscription")
    def subscribe(body: Subscription, request: Request, user=Depends(current_user)):
        with store.connect() as conn:
            # One row per device: a browser that signs in as someone else moves to that account.
            conn.execute(
                "INSERT INTO push_subscriptions(endpoint,user_id,session_hash,p256dh,auth,created_at) VALUES (?,?,?,?,?,?) "
                "ON CONFLICT(endpoint) DO UPDATE SET user_id=excluded.user_id, session_hash=excluded.session_hash, p256dh=excluded.p256dh, auth=excluded.auth, created_at=excluded.created_at",
                (body.endpoint, user["id"], session_hash(request), body.keys.p256dh, body.keys.auth, now_iso()))
            conn.execute(
                "DELETE FROM push_subscriptions WHERE user_id=? AND endpoint NOT IN (SELECT endpoint FROM push_subscriptions WHERE user_id=? ORDER BY created_at DESC LIMIT ?)",
                (user["id"], user["id"], MAX_SUBSCRIPTIONS))
        return {"ok": True}

    @app.delete("/api/push/subscription")
    def unsubscribe(body: Unsubscribe, user=Depends(current_user)):
        with store.connect() as conn:
            conn.execute("DELETE FROM push_subscriptions WHERE endpoint=? AND user_id=?", (body.endpoint.replace("\x00", ""), user["id"]))
        return {"ok": True}

    @app.get("/api/push/preferences")
    def get_preferences(user=Depends(current_user)):
        with store.connect() as conn:
            return preferences(conn, user["id"])

    @app.put("/api/push/categories/{category}")
    def switch_category(body: CategorySwitch, category: str = Path(max_length=40), user=Depends(current_user)):
        if category not in CATEGORIES:
            raise HTTPException(422, "Unknown notification type")
        with store.connect() as conn:
            # A row means "off", so everything starts on.
            (remove_mute if body.enabled else add_mute)(conn, user["id"], "category", category)
            return preferences(conn, user["id"])

    @app.put("/api/push/mutes/{kind}/{target_id}")
    def mute(kind: MuteKind, target_id: str = Path(min_length=1, max_length=TARGET_MAX), user=Depends(current_user)):
        with store.connect() as conn:
            if kind == "conversation":
                participant(conn, target_id, user["id"])  # 404 unless you're in it
            elif kind == "club" and ("\x00" in target_id or not conn.execute("SELECT 1 FROM clubs WHERE id=?", (target_id,)).fetchone()):
                raise HTTPException(404, "Club not found")
            elif kind == "post" and ("\x00" in target_id or not conn.execute("SELECT 1 FROM forum_posts WHERE id=?", (target_id,)).fetchone()):
                raise HTTPException(404, "Discussion not found")
            add_mute(conn, user["id"], kind, target_id)
            return preferences(conn, user["id"])

    @app.delete("/api/push/mutes/{kind}/{target_id}")
    def unmute(kind: MuteKind, target_id: str = Path(min_length=1, max_length=TARGET_MAX), user=Depends(current_user)):
        # No existence check, so a mute on something since deleted can still be cleared.
        with store.connect() as conn:
            remove_mute(conn, user["id"], kind, target_id.replace("\x00", ""))
            return preferences(conn, user["id"])
