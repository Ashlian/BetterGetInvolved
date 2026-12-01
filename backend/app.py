"""FastAPI API for the local BetterGetInvolved demonstration.

All user-owned records are scoped from the authenticated session, never a client
user id. SQLite is the local MVP store; this is not a production identity service.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import threading
import time
import uuid
import asyncio
import base64
from collections import defaultdict, deque
from contextlib import asynccontextmanager, contextmanager
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Literal
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from . import graph as club_graph
from . import live_events, messaging, social
from .db import SQLite, open_database
from .search import HybridIndex, MODEL_NAME, answer_faq, parse_constraints, same_campus, tokens


ROOT = Path(__file__).resolve().parents[1]
COOKIE = "bgi_session"
SESSION_SECONDS = 7 * 24 * 60 * 60
DEMO_ACCOUNTS = {
    "student@demo.local": ("StudentDemo2026!", "Alex Demo", "student"),
    "officer@demo.local": ("OfficerDemo2026!", "Jordan Demo", "officer"),
}
# Only Google accounts on these Workspace domains may sign in (ScarletMail by default).
DEFAULT_EMAIL_DOMAINS = "scarletmail.rutgers.edu"
GOOGLE_ISSUERS = ("accounts.google.com", "https://accounts.google.com")
# Contact details stay private to signed-in students; anonymous visitors get these placeholders.
EMAIL_PATTERN = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
DISCORD_PATTERN = re.compile(r"(?:https?://)?(?:www\.)?(?:discord\.gg|discord(?:app)?\.com/invite)/[\w-]+", re.I)
HIDDEN_EMAIL = "[email hidden: sign in to see]"
HIDDEN_DISCORD = "[Discord invite hidden: sign in to see]"
CLUB_TEXT_FIELDS = ("description", "mission", "meeting_schedule", "location", "eligibility", "membership_fee")


LOGO_MAX_BYTES = 1024 * 1024
# The club catalog is read on every list, search, and For you request; over a remote database
# that is most of the response time. Edits made through the API clear the copy at once; scripts
# that write to the database directly show up within this many seconds.
CATALOG_CACHE_SECONDS = 30
LOGO_PATH = re.compile(r"^/api/officer/clubs/[^/]+/logo$|^/api/profile/avatar$")
USERNAME_PATTERN = re.compile(r"^(?![.])(?!.*[.]$)[a-z0-9_.]{3,30}$")
AVATAR_TYPES = {"image/png", "image/jpeg", "image/webp"}
# SVG is deliberately excluded: it can carry scripts.
LOGO_SIGNATURES = (
    (b"\x89PNG\r\n\x1a\n", "image/png"),
    (b"\xff\xd8\xff", "image/jpeg"),
    (b"GIF87a", "image/gif"),
    (b"GIF89a", "image/gif"),
)


def logo_type(data):
    for signature, content_type in LOGO_SIGNATURES:
        if data.startswith(signature):
            return content_type
    if len(data) > 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def public_club(club, user):
    """The club as a visitor may see it: signed-in users get everything, others no contacts."""
    if user:
        return {**club, "contacts_hidden": False}
    hidden = False

    def scrub(text):
        nonlocal hidden
        cleaned = DISCORD_PATTERN.sub(HIDDEN_DISCORD, EMAIL_PATTERN.sub(HIDDEN_EMAIL, text))
        hidden = hidden or cleaned != text
        return cleaned

    out = dict(club)
    for key in ("contact_email", "discord"):
        if out.get(key):
            out[key] = ""
            hidden = True
    for key in CLUB_TEXT_FIELDS:
        if isinstance(out.get(key), str):
            out[key] = scrub(out[key])
    out["faqs"] = [{**faq, "question": scrub(faq["question"]), "answer": scrub(faq["answer"])} for faq in out.get("faqs", [])]
    out["contacts_hidden"] = hidden
    return out


logger = logging.getLogger("bettergetinvolved")


def google_token_verifier(client_id):
    """Verify a Google Identity Services ID token (signature, expiry, audience, issuer)."""
    def verify(credential):
        from google.auth.transport import requests as google_requests
        from google.oauth2 import id_token
        # A few seconds of slack: a server clock running slightly behind Google's otherwise
        # rejects fresh tokens as "used too early".
        return id_token.verify_oauth2_token(credential, google_requests.Request(), client_id, clock_skew_in_seconds=10)
    return verify


def now_iso():
    return datetime.now(timezone.utc).isoformat()


def password_hash(password, salt=None):
    salt = salt or secrets.token_hex(16)
    digest = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=32768, r=8, p=3, maxmem=64*1024*1024, dklen=32)
    return f"scrypt$32768$8$3${salt}${digest.hex()}"


def check_password(password, stored):
    try:
        _, n, r, p, salt, expected = stored.split("$")
        digest = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=int(n), r=int(r), p=int(p), maxmem=64*1024*1024, dklen=32)
        return hmac.compare_digest(digest.hex(), expected)
    except (ValueError, TypeError):
        return False


DUMMY_HASH = password_hash("timing-padding-not-a-user-password")


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Credentials(Input):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=False)
    email: str = Field(min_length=3, max_length=254)
    password: str = Field(min_length=1, max_length=128)

    @field_validator("email")
    @classmethod
    def valid_email(cls, value):
        value = value.strip().lower()
        if not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", value):
            raise ValueError("Enter a valid email address")
        return value


class Registration(Credentials):
    display_name: str = Field(min_length=1, max_length=80)

    @field_validator("display_name")
    @classmethod
    def valid_name(cls, value):
        if not value.strip():
            raise ValueError("Display name cannot be blank")
        return value.strip()

    @field_validator("password")
    @classmethod
    def strong_password(cls, value):
        if len(value) < 12:
            raise ValueError("Password must have at least 12 characters")
        return value


class Profile(Input):
    display_name: str | None = Field(default=None, min_length=1, max_length=80)
    major: str | None = Field(default=None, max_length=100)
    interests: list[str] | None = Field(default=None, max_length=20)
    goals: str | None = Field(default=None, max_length=1000)
    campus: str | None = Field(default=None, max_length=80)
    onboarded: bool | None = None
    # "" clears the username and 0 clears the class year; both are optional.
    username: str | None = Field(default=None, max_length=30)
    grad_year: int | None = Field(default=None, ge=0, le=2040)
    bio: str | None = Field(default=None, max_length=300)
    profile_visibility: Literal["private", "students"] | None = None
    message_access: Literal["students", "none"] | None = None

    @field_validator("username")
    @classmethod
    def valid_username(cls, value):
        if value is None:
            return value
        value = value.lower().lstrip("@")
        if value and not USERNAME_PATTERN.match(value):
            raise ValueError("Usernames are 3 to 30 letters, numbers, underscores, or periods, and can't start or end with a period")
        return value

    @field_validator("grad_year")
    @classmethod
    def valid_year(cls, value):
        if value and value < 2000:
            raise ValueError("Enter a class year between 2000 and 2040")
        return value

    @field_validator("bio")
    @classmethod
    def plain_bio(cls, value):
        if value is not None and re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", value):
            raise ValueError("Bio contains unsupported characters")
        return value

    @field_validator("interests")
    @classmethod
    def bounded_interests(cls, value):
        if value is not None and any(not item.strip() or len(item) > 60 for item in value):
            raise ValueError("Each interest must contain 1 to 60 characters")
        return list(dict.fromkeys(item.strip() for item in value)) if value is not None else value


class ManagerInput(Input):
    netid: str = Field(min_length=1, max_length=40)

    @field_validator("netid")
    @classmethod
    def valid_netid(cls, value):
        value = value.strip().lower().lstrip("@").split("@")[0]
        if not re.fullmatch(r"[a-z0-9]{1,30}", value):
            raise ValueError("Enter a NetID: letters and numbers, like abc123")
        return value


class GoogleCredential(Input):
    credential: str = Field(min_length=20, max_length=4096)


class Question(Input):
    question: str = Field(min_length=3, max_length=500)


class RSVP(Input):
    status: Literal["interested", "going", "none"]


class Report(Input):
    kind: Literal["club", "event", "answer", "forum_post", "forum_comment", "conversation", "profile"]
    target_id: str = Field(min_length=1, max_length=100)
    reason: str = Field(min_length=5, max_length=2000)


class ForumPostCreate(Input):
    club_id: str = Field(min_length=1, max_length=100)
    title: str = Field(min_length=3, max_length=160)
    body: str = Field(min_length=1, max_length=10000)

    @field_validator("club_id", "title", "body")
    @classmethod
    def plain_text(cls, value):
        if re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", value):
            raise ValueError("Text cannot contain control characters")
        try:
            value.encode("utf-8")
        except UnicodeEncodeError:
            raise ValueError("Text must contain valid Unicode")
        return value


class ForumCommentCreate(Input):
    body: str = Field(min_length=1, max_length=3000)

    @field_validator("body")
    @classmethod
    def plain_text(cls, value):
        return ForumPostCreate.plain_text(value)


def safe_url(value, allow_blank=True):
    if not value and allow_blank:
        return value
    parsed = urlparse(value)
    if parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username or parsed.password:
        raise ValueError("Use an http or https URL without embedded credentials")
    return value


class EventCreate(Input):
    club_id: str = Field(min_length=1, max_length=100)
    title: str = Field(min_length=3, max_length=150)
    description: str = Field(min_length=10, max_length=5000)
    starts_at: datetime
    ends_at: datetime
    campus: str = Field(min_length=1, max_length=80)
    location: str = Field(min_length=1, max_length=200)
    category: str = Field(min_length=1, max_length=80)
    cost: float = Field(ge=0, le=10000, allow_inf_nan=False)
    beginner_friendly: bool
    registration_url: str = Field(default="", max_length=1000)
    accessibility: str = Field(default="Contact the club for accessibility details.", max_length=1000)

    @field_validator("registration_url")
    @classmethod
    def valid_url(cls, value):
        return safe_url(value)

    @model_validator(mode="after")
    def validate_dates(self):
        if self.starts_at.utcoffset() is None or self.ends_at.utcoffset() is None:
            raise ValueError("Event dates must include a timezone")
        if self.ends_at <= self.starts_at:
            raise ValueError("End time must be after start time")
        if self.ends_at - self.starts_at > timedelta(days=14):
            raise ValueError("An event cannot last longer than 14 days")
        return self


class EventPatch(Input):
    club_id: str | None = Field(default=None, min_length=1, max_length=100)
    title: str | None = Field(default=None, min_length=3, max_length=150)
    description: str | None = Field(default=None, min_length=10, max_length=5000)
    starts_at: datetime | None = None
    ends_at: datetime | None = None
    campus: str | None = Field(default=None, min_length=1, max_length=80)
    location: str | None = Field(default=None, min_length=1, max_length=200)
    category: str | None = Field(default=None, min_length=1, max_length=80)
    cost: float | None = Field(default=None, ge=0, le=10000, allow_inf_nan=False)
    beginner_friendly: bool | None = None
    registration_url: str | None = Field(default=None, max_length=1000)
    accessibility: str | None = Field(default=None, max_length=1000)
    status: Literal["scheduled", "cancelled"] | None = None


class FAQ(Input):
    question: str = Field(min_length=3, max_length=300)
    answer: str = Field(min_length=3, max_length=1500)


class ClubPatch(Input):
    name: str | None = Field(default=None, min_length=2, max_length=150)
    short_name: str | None = Field(default=None, min_length=1, max_length=15)
    category: str | None = Field(default=None, min_length=1, max_length=80)
    description: str | None = Field(default=None, min_length=10, max_length=5000)
    mission: str | None = Field(default=None, max_length=2000)
    interests: list[str] | None = Field(default=None, max_length=20)
    campus: str | None = Field(default=None, max_length=80)
    location: str | None = Field(default=None, max_length=200)
    meeting_schedule: str | None = Field(default=None, max_length=300)
    color: str | None = Field(default=None, pattern=r"^#[0-9A-Fa-f]{6}$")
    beginner_friendly: bool | None = None
    membership_fee: str | None = Field(default=None, max_length=200)
    eligibility: str | None = Field(default=None, max_length=500)
    contact_email: str | None = Field(default=None, max_length=254)
    website: str | None = Field(default=None, max_length=1000)
    instagram: str | None = Field(default=None, max_length=1000)
    discord: str | None = Field(default=None, max_length=1000)
    faqs: list[FAQ] | None = Field(default=None, max_length=30)

    @field_validator("interests")
    @classmethod
    def clean_tags(cls, value):
        if value is None:
            return value
        tags = list(dict.fromkeys(re.sub(r"\s+", " ", tag).strip() for tag in value))
        if any(not tag or len(tag) > 60 for tag in tags):
            raise ValueError("Each tag must contain 1 to 60 characters")
        return tags

    @field_validator("website", "instagram", "discord")
    @classmethod
    def valid_url(cls, value):
        return safe_url(value) if value is not None else None

    @field_validator("contact_email")
    @classmethod
    def valid_email(cls, value):
        if value and not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", value):
            raise ValueError("Enter a valid contact email")
        return value


SCHEMA = """
CREATE TABLE IF NOT EXISTS clubs(id TEXT PRIMARY KEY, payload TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS events(id TEXT PRIMARY KEY, club_id TEXT NOT NULL REFERENCES clubs(id), title_key TEXT NOT NULL, starts_at TEXT NOT NULL, payload TEXT NOT NULL, UNIQUE(club_id,title_key,starts_at));
CREATE TABLE IF NOT EXISTS users(id TEXT PRIMARY KEY, email TEXT UNIQUE NOT NULL, password_hash TEXT NOT NULL, display_name TEXT NOT NULL, role TEXT NOT NULL CHECK(role IN ('student','officer','admin')), interests TEXT NOT NULL DEFAULT '[]', goals TEXT NOT NULL DEFAULT '', campus TEXT NOT NULL DEFAULT '', onboarded INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL, major TEXT NOT NULL DEFAULT '', google_sub TEXT);
CREATE TABLE IF NOT EXISTS sessions(token_hash TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE, expires_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS officers(user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE, club_id TEXT NOT NULL REFERENCES clubs(id), PRIMARY KEY(user_id,club_id));
CREATE TABLE IF NOT EXISTS graph_edges(src TEXT NOT NULL, dst TEXT NOT NULL, kind TEXT NOT NULL, weight REAL NOT NULL, PRIMARY KEY(src,dst,kind));
CREATE INDEX IF NOT EXISTS graph_edges_dst_idx ON graph_edges(dst);
CREATE TABLE IF NOT EXISTS user_avatars(user_id TEXT PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE, content_type TEXT NOT NULL, data TEXT NOT NULL, updated_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS club_logos(club_id TEXT PRIMARY KEY REFERENCES clubs(id) ON DELETE CASCADE, content_type TEXT NOT NULL, data TEXT NOT NULL, updated_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS club_manager_sources(club_id TEXT NOT NULL REFERENCES clubs(id) ON DELETE CASCADE, email TEXT NOT NULL, found_at TEXT NOT NULL, PRIMARY KEY(club_id,email));
CREATE TABLE IF NOT EXISTS club_owner_invites(email TEXT NOT NULL, club_id TEXT NOT NULL REFERENCES clubs(id) ON DELETE CASCADE, created_at TEXT NOT NULL, PRIMARY KEY(email,club_id));
CREATE TABLE IF NOT EXISTS follows(user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE, club_id TEXT NOT NULL REFERENCES clubs(id), PRIMARY KEY(user_id,club_id));
CREATE TABLE IF NOT EXISTS bookmarks(user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE, club_id TEXT NOT NULL REFERENCES clubs(id), PRIMARY KEY(user_id,club_id));
CREATE TABLE IF NOT EXISTS dismissals(user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE, club_id TEXT NOT NULL REFERENCES clubs(id), PRIMARY KEY(user_id,club_id));
CREATE TABLE IF NOT EXISTS saves(user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE, event_id TEXT NOT NULL REFERENCES events(id), PRIMARY KEY(user_id,event_id));
CREATE TABLE IF NOT EXISTS rsvps(user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE, event_id TEXT NOT NULL REFERENCES events(id), status TEXT NOT NULL CHECK(status IN ('interested','going')), PRIMARY KEY(user_id,event_id));
CREATE TABLE IF NOT EXISTS live_events(id TEXT PRIMARY KEY, starts_at TEXT NOT NULL, payload TEXT NOT NULL, synced_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS live_saves(user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE, event_id TEXT NOT NULL REFERENCES live_events(id), PRIMARY KEY(user_id,event_id));
CREATE TABLE IF NOT EXISTS sync_state(key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS reports(id TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE, kind TEXT NOT NULL, target_id TEXT NOT NULL, reason TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS forum_posts(id TEXT PRIMARY KEY, club_id TEXT NOT NULL REFERENCES clubs(id) ON DELETE CASCADE, author_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE, title TEXT NOT NULL, body TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS forum_comments(id TEXT PRIMARY KEY, post_id TEXT NOT NULL REFERENCES forum_posts(id) ON DELETE CASCADE, author_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE, body TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS forum_posts_newest_idx ON forum_posts(created_at DESC,id DESC);
CREATE INDEX IF NOT EXISTS forum_posts_club_idx ON forum_posts(club_id,created_at DESC,id DESC);
CREATE INDEX IF NOT EXISTS forum_posts_author_idx ON forum_posts(author_id);
CREATE INDEX IF NOT EXISTS forum_comments_thread_idx ON forum_comments(post_id,created_at,id);
CREATE INDEX IF NOT EXISTS forum_comments_author_idx ON forum_comments(author_id);
""" + messaging.MESSAGE_SCHEMA + social.FRIEND_SCHEMA


# Standard SQL shared by SQLite and Postgres. Last activity is derived from
# remaining comments, so cascading account deletion cannot leave stale counts.
FORUM_POST_SELECT = """
SELECT p.id,p.club_id,p.title,p.body,p.author_id,p.created_at,
       u.display_name AS author_name,u.username AS author_username,u.profile_visibility AS author_visibility,u.avatar_version AS author_avatar,
       (SELECT COUNT(*) FROM officers ao WHERE ao.user_id=p.author_id AND ao.club_id=p.club_id) AS author_manages,c.payload AS club_payload,
       COALESCE(a.comment_count,0) AS comment_count,
       CASE WHEN a.last_comment_at>p.updated_at THEN a.last_comment_at
            ELSE p.updated_at END AS last_activity_at
FROM forum_posts p
JOIN users u ON u.id=p.author_id
JOIN clubs c ON c.id=p.club_id
LEFT JOIN (SELECT post_id,COUNT(*) AS comment_count,MAX(created_at) AS last_comment_at
           FROM forum_comments GROUP BY post_id) a ON a.post_id=p.id
"""
FORUM_COMMENT_SELECT = """
SELECT c.*,u.display_name AS author_name,u.username AS author_username,u.profile_visibility AS author_visibility,u.avatar_version AS author_avatar,
       (SELECT COUNT(*) FROM officers ao WHERE ao.user_id=c.author_id AND ao.club_id=p.club_id) AS author_manages
FROM forum_comments c JOIN users u ON u.id=c.author_id JOIN forum_posts p ON p.id=c.post_id
"""
FORUM_COMMENT_LIMIT = 1000


class Store:
    def __init__(self, database):
        # A plain path keeps the original SQLite behavior.
        self.db = database if hasattr(database, "connect") else SQLite(database)
        self.IntegrityError = self.db.IntegrityError
        self.catalog = None  # (fetched at, raw club payloads)
        self.catalog_lock = threading.Lock()

    def connect(self):
        return self.db.connect()

    def columns(self, conn, table):
        if self.db.kind == "sqlite":
            return {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
        return {row[0] for row in conn.execute("SELECT column_name FROM information_schema.columns WHERE table_schema=current_schema() AND table_name=?", (table,))}

    def migrate(self):
        """Add columns introduced after a database was first created (CREATE TABLE won't)."""
        with self.connect() as conn:
            existing = self.columns(conn, "users")
            if "major" not in existing:
                conn.execute("ALTER TABLE users ADD COLUMN major TEXT NOT NULL DEFAULT ''")
            if "google_sub" not in existing:
                conn.execute("ALTER TABLE users ADD COLUMN google_sub TEXT")
            conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS users_google_sub_idx ON users(google_sub)")
            # Profile page fields. avatar_version is the photo's upload time, so its URL changes
            # when the photo does and browsers can cache it in between.
            for column, definition in (("username", "TEXT"), ("grad_year", "INTEGER"), ("bio", "TEXT NOT NULL DEFAULT ''"),
                                       ("profile_visibility", "TEXT NOT NULL DEFAULT 'private' CHECK (profile_visibility IN ('private','students'))"),
                                       # Who may start a direct message with this student.
                                       ("message_access", "TEXT NOT NULL DEFAULT 'students' CHECK (message_access IN ('students','none'))"),
                                       ("avatar_version", "INTEGER"), ("netid", "TEXT")):
                if column not in existing:
                    conn.execute(f"ALTER TABLE users ADD COLUMN {column} {definition}")
            conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS users_username_idx ON users(username)")
            # Every account's public identifier: the NetID part of its ScarletMail address.
            conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS users_netid_idx ON users(netid)")
            social.backfill_netids(conn)
            # When a club was followed, so friends see recent follows first. Older follows have none.
            if "created_at" not in self.columns(conn, "follows"):
                conn.execute("ALTER TABLE follows ADD COLUMN created_at TEXT")
            messaging.migrate(conn, self.db.kind, self.columns)

    def initialize(self, seed_path, demo_mode, email_domains=(DEFAULT_EMAIL_DOMAINS,)):
        self.db.create_schema(SCHEMA)
        self.migrate()
        with self.connect() as conn:
            # Idempotent seed import. Officer edits survive server restarts.
            # The real catalog is not in Git (it contains students' contact emails). Without it,
            # start with no imported clubs; a shared Supabase database already holds them.
            seed = json.loads(Path(seed_path).read_text(encoding="utf-8")) if Path(seed_path).exists() else []
            # A bare list is the real club catalog (data/rutgers_clubs.json): clubs only and no
            # sample events. Real clubs are never handed to the demo officer; in demo mode it
            # gets one clearly labeled demo club (data/demo_club.json) to manage instead.
            fixture = isinstance(seed, dict)
            officer_clubs = []
            if not fixture:
                seed = {"clubs": seed, "events": []}
                demo_club = ROOT / "data" / "demo_club.json"
                if demo_mode and demo_club.exists():  # data/ isn't deployed with the API on Vercel
                    officer_clubs = [json.loads(demo_club.read_text(encoding="utf-8"))]
                    seed["clubs"] = seed["clubs"] + officer_clubs
            for club in seed["clubs"]:
                conn.execute("INSERT INTO clubs VALUES (?,?) ON CONFLICT DO NOTHING", (club["id"], json.dumps(club)))
            for event in seed["events"]:
                conn.execute("INSERT INTO events VALUES (?,?,?,?,?) ON CONFLICT DO NOTHING", (event["id"], event["club_id"], event["title"].strip().casefold(), datetime.fromisoformat(event["starts_at"]).astimezone(timezone.utc).isoformat(), json.dumps(event)))
            if demo_mode:
                for email, (password, name, role) in DEMO_ACCOUNTS.items():
                    user_id = "demo-" + role
                    existing = conn.execute("SELECT id FROM users WHERE email=?",(email,)).fetchone()
                    # Never promote a real account that happens to own a fixture
                    # address when switching an existing database into demo mode.
                    if existing and existing["id"] != user_id:
                        continue
                    conn.execute("INSERT INTO users(id,email,password_hash,display_name,role,interests,goals,campus,onboarded,created_at) VALUES (?,?,?,?,?,?,?,?,?,?) ON CONFLICT DO NOTHING", (user_id,email,password_hash(password),name,role,json.dumps(["Technology", "Community Service"]),"Meet people and learn something new", "Busch", 1,now_iso()))
                    if not existing:
                        social.assign_netid(conn, user_id, email)
                    if role == "officer" and (officer_clubs or (fixture and seed["clubs"])):
                        assigned = officer_clubs or [seed["clubs"][0]]
                        technology = next((c for c in seed["clubs"] if c["category"].lower() == "technology"), None)
                        if fixture and technology:
                            assigned.append(technology)
                        for club in assigned:
                            conn.execute("INSERT INTO officers VALUES (?,?) ON CONFLICT DO NOTHING", (user_id,club["id"]))
            else:
                # A previously used demo database must not preserve known logins.
                conn.execute("DELETE FROM users WHERE id IN ('demo-student','demo-officer')")
        # After the clubs are loaded, so a new database's clubs are scanned too.
        self.scan_club_managers(email_domains)

    def scan_club_managers(self, email_domains):
        """Make each address on the allowed domains found in a club's info (usually its contact
        email) a manager: right away if the account exists, otherwise on first sign-in. Each address
        is used once per club, so a manager removed later isn't added back."""
        pattern = re.compile(r"[A-Za-z0-9._%+-]+@(?:" + "|".join(re.escape(d) for d in email_domains) + r")\b", re.I)
        with self.connect() as conn:
            done = {(r[0], r[1]) for r in conn.execute("SELECT club_id,email FROM club_manager_sources")}
            for club_id, payload in conn.execute("SELECT id,payload FROM clubs").fetchall():
                club = json.loads(payload)
                text = " ".join([club.get("contact_email") or "", *(str(club.get(key) or "") for key in CLUB_TEXT_FIELDS), *(f"{faq.get('question', '')} {faq.get('answer', '')}" for faq in club.get("faqs") or [])])
                for email in sorted({match.lower() for match in pattern.findall(text)}):
                    if (club_id, email) not in done:
                        conn.execute("INSERT INTO club_manager_sources(club_id,email,found_at) VALUES (?,?,?) ON CONFLICT DO NOTHING", (club_id, email, now_iso()))
                        grant_club_owner(conn, club_id, email)

    def load_graph(self):
        """(fingerprint, edges) of the stored club graph, or (None, [])."""
        with self.connect() as conn:
            state = conn.execute("SELECT value FROM sync_state WHERE key='club_graph'").fetchone()
            if not state:
                return None, []
            edges = [(r[0], r[1], r[2], float(r[3])) for r in conn.execute("SELECT src,dst,kind,weight FROM graph_edges")]
        return json.loads(state[0]).get("fingerprint"), edges

    def save_graph(self, edges, fingerprint, stats):
        with self.connect() as conn:
            # One transaction: readers see either the old graph or the new one.
            conn.execute("DELETE FROM graph_edges")
            for start in range(0, len(edges), 400):
                chunk = edges[start:start + 400]
                conn.execute("INSERT INTO graph_edges(src,dst,kind,weight) VALUES " + ",".join("(?,?,?,?)" for _ in chunk), [value for edge in chunk for value in edge])
            conn.execute("INSERT INTO sync_state VALUES ('club_graph',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (json.dumps({"fingerprint": fingerprint, "built_at": now_iso(), **stats}),))

    def replace_live_events(self, events, synced_at):
        """Upsert the feed. Rows are never deleted, so saved events keep their details."""
        with self.connect() as conn:
            for event in events:
                conn.execute("INSERT INTO live_events VALUES (?,?,?,?) ON CONFLICT(id) DO UPDATE SET starts_at=excluded.starts_at,payload=excluded.payload,synced_at=excluded.synced_at", (event["id"], datetime.fromisoformat(event["starts_at"]).astimezone(timezone.utc).isoformat(), json.dumps(event), synced_at))
            conn.execute("INSERT INTO sync_state VALUES ('live_events',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (json.dumps({"synced_at": synced_at, "ids": [e["id"] for e in events], "error": ""}),))

    def record_sync_error(self, message):
        with self.connect() as conn:
            row = conn.execute("SELECT value FROM sync_state WHERE key='live_events'").fetchone()
            state = json.loads(row[0]) if row else {"synced_at": "", "ids": []}
            state["error"] = message
            conn.execute("INSERT INTO sync_state VALUES ('live_events',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (json.dumps(state),))

    def live_state(self):
        with self.connect() as conn:
            row = conn.execute("SELECT value FROM sync_state WHERE key='live_events'").fetchone()
        return json.loads(row[0]) if row else {"synced_at": "", "ids": [], "error": ""}

    def live_records(self, ids=None):
        """Events in the latest feed, or any stored rows by id (for saved items)."""
        wanted = list(self.live_state()["ids"] if ids is None else ids)
        if not wanted:
            return []
        with self.connect() as conn:
            rows = conn.execute(f"SELECT payload FROM live_events WHERE id IN ({','.join('?'*len(wanted))}) ORDER BY starts_at", wanted).fetchall()
        return [json.loads(row[0]) for row in rows]

    def live_record(self, event_id):
        with self.connect() as conn:
            row = conn.execute("SELECT payload FROM live_events WHERE id=?", (event_id,)).fetchone()
        if not row:
            raise HTTPException(404, "Event not found")
        return json.loads(row[0])

    def records(self, table):
        assert table in ("clubs", "events")
        if table == "clubs":
            with self.catalog_lock:
                if not self.catalog or time.monotonic() - self.catalog[0] > CATALOG_CACHE_SECONDS:
                    with self.connect() as conn:
                        self.catalog = (time.monotonic(), [row[0] for row in conn.execute("SELECT payload FROM clubs ORDER BY id")])
                payloads = self.catalog[1]
            # Parse per call so no caller can change the shared copy.
            return [json.loads(payload) for payload in payloads]
        with self.connect() as conn:
            return [json.loads(row[0]) for row in conn.execute(f"SELECT payload FROM {table} ORDER BY id")]

    def forget_catalog(self):
        with self.catalog_lock:
            self.catalog = None

    def record(self, table, item_id):
        assert table in ("clubs", "events")
        with self.connect() as conn:
            row = conn.execute(f"SELECT payload FROM {table} WHERE id=?", (item_id,)).fetchone()
        if not row:
            raise HTTPException(404, "Club not found" if table == "clubs" else "Event not found")
        return json.loads(row[0])


def claim_club_invites(conn, user_id, email):
    """Turn ownership granted to an email address into ownership by this account."""
    conn.execute("INSERT INTO officers(user_id,club_id) SELECT ?,club_id FROM club_owner_invites WHERE email=? ON CONFLICT DO NOTHING", (user_id, email.lower()))
    conn.execute("DELETE FROM club_owner_invites WHERE email=?", (email.lower(),))


def grant_club_owner(conn, club_id, email):
    """Make an email address an owner of a club: directly if the account exists, else on first sign-in."""
    email = email.strip().lower()
    row = conn.execute("SELECT id FROM users WHERE email=?", (email,)).fetchone()
    if row:
        conn.execute("INSERT INTO officers(user_id,club_id) VALUES (?,?) ON CONFLICT DO NOTHING", (row[0], club_id))
        return "granted"
    conn.execute("INSERT INTO club_owner_invites(email,club_id,created_at) VALUES (?,?,?) ON CONFLICT DO NOTHING", (email, club_id, now_iso()))
    return "invited"


def avatar_url(row):
    return f"/api/users/{row['id']}/avatar?v={row['avatar_version']}" if row["avatar_version"] else None


def public_user(row):
    """The signed-in user's own account, as only they see it."""
    return {"id": row["id"], "email": row["email"], "display_name": row["display_name"], "role": row["role"], "major": row["major"], "interests": json.loads(row["interests"]), "goals": row["goals"], "campus": row["campus"], "onboarded": bool(row["onboarded"]),
            "username": row["username"], "grad_year": row["grad_year"], "bio": row["bio"], "profile_visibility": row["profile_visibility"], "message_access": row["message_access"], "avatar_url": avatar_url(row), "netid": row["netid"]}


def student_profile(row):
    """What another signed-in student sees: never email, goals, role, or RSVPs."""
    return {"id": row["id"], "netid": row["netid"], "display_name": row["display_name"], "username": row["username"], "major": row["major"], "grad_year": row["grad_year"], "campus": row["campus"], "bio": row["bio"], "interests": json.loads(row["interests"]), "avatar_url": avatar_url(row)}


def can_see_profile(viewer, row, conn=None):
    """Private profiles are for their owner and friends; shared ones for every signed-in student.
    Without a connection, friendship isn't checked (forum lists show only what's shared)."""
    if not (viewer and row):
        return False
    if viewer["id"] == row["id"] or row["profile_visibility"] == "students":
        return True
    return bool(conn) and social.are_friends(conn, viewer["id"], row["id"])


def student_card(row, viewer, conn=None):
    """The short form used in lists. A private profile shows only the name and NetID."""
    shared = can_see_profile(viewer, row, conn)
    return {"id": row["id"], "netid": row["netid"], "display_name": row["display_name"], "shared": shared, "username": row["username"] if shared else None, "avatar_url": avatar_url(row) if shared else None}


LIVE_SYNC_SECONDS = 3 * 60 * 60


def create_app(db_path=None, seed_path=None, demo_mode=None, live_sync=None, database_url=None, db_schema="public", google_client_id=None, google_verifier=None):
    # On Vercel the defaults flip to production: no demo accounts, and no background sync
    # thread (serverless functions freeze between requests; a cron request syncs instead).
    serverless = bool(os.getenv("VERCEL"))
    demo_mode = os.getenv("DEMO_MODE", "0" if serverless else "1") == "1" if demo_mode is None else demo_mode
    live_sync = os.getenv("LIVE_EVENTS_SYNC", "0" if serverless else "1") == "1" if live_sync is None else live_sync
    if serverless and not db_path and not (database_url or os.getenv("DATABASE_URL")):
        # Vercel's file system is read-only, so the local SQLite fallback cannot work there.
        raise RuntimeError("DATABASE_URL is not set. Add the Supabase connection string to this Vercel project's environment variables.")
    # An explicit file path (tests) always means SQLite; otherwise DATABASE_URL
    # selects Supabase Postgres, falling back to the local SQLite file.
    database_url = database_url if database_url is not None else (None if db_path else os.getenv("DATABASE_URL"))
    store = Store(open_database(database_url, db_path or os.getenv("DATABASE_PATH", str(ROOT / "backend" / "local.db")), db_schema))
    seed_path = seed_path or ROOT / "data" / "rutgers_clubs.json"
    allowed_origins = {o.strip().rstrip("/") for o in os.getenv("ALLOWED_ORIGINS", "http://localhost:3000,http://127.0.0.1:3000,http://localhost:8000,http://127.0.0.1:8000").split(",") if o.strip()}
    # Shared with the Next.js proxy. When set, the API answers only requests that came through
    # that proxy, and trusts the visitor IP and site host the proxy reports.
    proxy_secret = os.getenv("PROXY_SECRET", "").strip()
    cron_secret = os.getenv("CRON_SECRET", "").strip()
    demo_hosts = set(os.getenv("DEMO_ALLOWED_HOSTS", "localhost,127.0.0.1,::1,testserver").split(","))
    reference = os.getenv("DEMO_REFERENCE_DATE", "2026-10-22") if demo_mode else None
    google_client_id = os.getenv("GOOGLE_CLIENT_ID", "").strip() if google_client_id is None else google_client_id
    verify_google = google_verifier or (google_token_verifier(google_client_id) if google_client_id else None)
    email_domains = [d.strip().lower() for d in os.getenv("ALLOWED_EMAIL_DOMAINS", DEFAULT_EMAIL_DOMAINS).split(",") if d.strip()]
    club_index, event_index = HybridIndex(), HybridIndex()
    windows = defaultdict(deque)
    rate_lock = threading.Lock()

    stop_sync = threading.Event()

    def sync_live_events():
        try:
            store.replace_live_events(live_events.select_events(live_events.fetch_upcoming()), now_iso())
        except Exception as exc:  # Network or feed errors keep the last good copy.
            store.record_sync_error(f"{type(exc).__name__}: {exc}"[:300])

    def sync_loop():
        while not stop_sync.is_set():
            synced = store.live_state()["synced_at"]
            age = (datetime.now(timezone.utc) - datetime.fromisoformat(synced)).total_seconds() if synced else None
            if age is None or age >= LIVE_SYNC_SECONDS:
                sync_live_events()
                age = 0
            stop_sync.wait(max(60, LIVE_SYNC_SECONDS - age))

    ready = {"done": False}
    ready_lock = threading.Lock()

    def ensure_ready():
        """Create or migrate tables once per process. Runs at startup, and on the first request
        in case the host (a serverless platform) skips ASGI lifespan events."""
        if ready["done"]:
            return
        with ready_lock:
            if not ready["done"]:
                store.initialize(seed_path, demo_mode, email_domains)
                ready["done"] = True

    @asynccontextmanager
    async def lifespan(app):
        ensure_ready()
        if live_sync:
            threading.Thread(target=sync_loop, name="live-events-sync", daemon=True).start()
        yield
        stop_sync.set()
        store.db.close()

    app = FastAPI(title="BetterGetInvolved API", version="0.1.0", lifespan=lifespan)
    app.state.store, app.state.club_index = store, club_index
    app.state.demo_mode = demo_mode
    app.state.sync_live_events = sync_live_events

    @app.exception_handler(RequestValidationError)
    async def validation_error(request, exc):
        message = "; ".join(".".join(str(p) for p in err["loc"][1:]) + ": " + err["msg"] for err in exc.errors())
        return JSONResponse(status_code=422, content={"detail": message})

    @app.middleware("http")
    async def security(request: Request, call_next):
        path = request.url.path
        via_proxy = bool(proxy_secret) and hmac.compare_digest(request.headers.get("x-bgi-proxy-secret", ""), proxy_secret)
        if proxy_secret and not via_proxy:
            return JSONResponse(status_code=403, content={"detail": "Use the site's /api routes"})
        if demo_mode and request.url.hostname not in demo_hosts:
            return JSONResponse(status_code=403, content={"detail": "Demo mode is restricted to local hosts"})
        if not ready["done"]:
            await asyncio.to_thread(ensure_ready)
        if request.method not in ("GET", "HEAD", "OPTIONS"):
            origin = (request.headers.get("origin") or "").rstrip("/")
            # Same-site writes only: the origin must be listed, or (behind the proxy) be the very
            # site the request was made to, which also covers Vercel preview URLs.
            same_site = via_proxy and origin and urlparse(origin).netloc == request.headers.get("x-bgi-site-host", "")
            if origin not in allowed_origins and not same_site:
                return JSONResponse(status_code=403, content={"detail": "Request origin is not allowed"})
            try:
                if int(request.headers.get("content-length", "0")) > (LOGO_MAX_BYTES if LOGO_PATH.match(path) else 65536):
                    return JSONResponse(status_code=413, content={"detail": "Request body is too large"})
            except ValueError:
                return JSONResponse(status_code=400, content={"detail": "Invalid content length"})
        client_ip = (request.headers.get("x-bgi-client-ip", "").strip() if via_proxy else "") or (request.client.host if request.client else "unknown")
        bucket = "auth" if path in ("/api/auth/login", "/api/auth/register", "/api/auth/google") else "faq" if path.endswith("/faq") else "message_write" if path.startswith("/api/conversations") and request.method == "POST" and not path.endswith("/read") else "forum_write" if path.startswith("/api/forums") and request.method in ("POST", "PUT", "PATCH", "DELETE") else "general"
        limit = {"auth": 15, "faq": 25, "forum_write": 30, "message_write": 30, "general": 300}[bucket]
        timestamp = time.monotonic()
        with rate_lock:
            key = (client_ip, bucket)
            queue = windows[key]
            while queue and queue[0] < timestamp - 60:
                queue.popleft()
            if len(queue) >= limit:
                return JSONResponse(status_code=429, content={"detail": "Too many requests. Try again in a minute."}, headers={"Retry-After": "60"})
            queue.append(timestamp)
            # Prune inactive client buckets instead of retaining arbitrary IPs forever.
            if len(windows) > 10000:
                for old_key in list(windows):
                    if not windows[old_key] or windows[old_key][-1] < timestamp - 60:
                        del windows[old_key]
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "same-origin"
        if path.startswith(("/api/auth", "/api/profile", "/api/saved", "/api/recommendations", "/api/officer", "/api/forums", "/api/inbox", "/api/conversations", "/api/notifications", "/api/announcements")) or path.endswith("/managers") or (path.startswith("/api/users/") and not path.endswith("/avatar")):
            response.headers["Cache-Control"] = "no-store"
        return response

    def current_user(request: Request):
        token = request.cookies.get(COOKIE)
        if not token:
            raise HTTPException(401, "Sign in to continue")
        digest = hashlib.sha256(token.encode()).hexdigest()
        with store.connect() as conn:
            row = conn.execute("SELECT u.* FROM users u JOIN sessions s ON u.id=s.user_id WHERE s.token_hash=? AND s.expires_at>?", (digest,time.time())).fetchone()
        if not row:
            raise HTTPException(401, "Your session expired. Please sign in again.")
        return public_user(row)

    def optional_user(request):
        if not request.cookies.get(COOKIE):
            return None
        try:
            return current_user(request)
        except HTTPException:
            return None

    def owned_club_ids(user_id):
        with store.connect() as conn:
            return [r[0] for r in conn.execute("SELECT club_id FROM officers WHERE user_id=? ORDER BY club_id", (user_id,))]

    def account(row):
        """The signed-in user's own view of their account, including the clubs they manage."""
        return {**public_user(row), "managed_club_ids": owned_club_ids(row["id"])}

    def officer(user=Depends(current_user)):
        # Club manager access comes from owning a club, not from a global role.
        if user["role"] != "admin" and not owned_club_ids(user["id"]):
            raise HTTPException(403, "You don't manage any clubs")
        return user

    def officer_scope(user, club_id):
        if user["role"] == "admin":
            return
        with store.connect() as conn:
            assigned = conn.execute("SELECT 1 FROM officers WHERE user_id=? AND club_id=?", (user["id"],club_id)).fetchone()
        if not assigned:
            raise HTTPException(403, "You can only manage your assigned clubs")

    def start_session(response, user_id):
        token = secrets.token_urlsafe(32)
        with store.connect() as conn:
            conn.execute("DELETE FROM sessions WHERE expires_at<=?", (time.time(),))
            conn.execute("INSERT INTO sessions VALUES (?,?,?)", (hashlib.sha256(token.encode()).hexdigest(),user_id,time.time()+SESSION_SECONDS))
        response.set_cookie(COOKIE, token, max_age=SESSION_SECONDS, httponly=True, secure=os.getenv("COOKIE_SECURE", "0" if demo_mode else "1") == "1", samesite="lax", path="/")

    def reference_day():
        return date.fromisoformat(reference) if reference else datetime.now(ZoneInfo("America/New_York")).date()

    @app.get("/api/health")
    def health():
        return {"status": "ok", "data_mode": "synthetic_demo" if demo_mode else "local", "database": store.db.kind, "embedding_model": MODEL_NAME}

    def can_delete_forum(author_id, user):
        return bool(user and (user["id"] == author_id or user["role"] == "admin"))

    def author_handle(row, user):
        visible = user and (user["id"] == row["author_id"] or row["author_visibility"] == "students")
        return row["author_username"] if visible else None

    def author_fields(row, user):
        """Who wrote it. Signed-in students can open any author; a private profile shows only the name."""
        visible = user and (user["id"] == row["author_id"] or row["author_visibility"] == "students")
        return {"author_name": row["author_name"], "author_username": author_handle(row, user), **({"author_id": row["author_id"]} if user else {}),
                "author_avatar_url": avatar_url({"id": row["author_id"], "avatar_version": row["author_avatar"]}) if visible else None,
                "author_is_manager": bool(user and row["author_manages"])}

    def public_forum_post(row, user):
        return {"id":row["id"],"club_id":row["club_id"],"club_name":json.loads(row["club_payload"])["name"],"title":row["title"],"body":row["body"],**author_fields(row,user),"created_at":row["created_at"],"updated_at":row["last_activity_at"],"comment_count":row["comment_count"],"can_delete":can_delete_forum(row["author_id"],user)}

    def public_forum_comment(row, user):
        return {"id":row["id"],"post_id":row["post_id"],"body":row["body"],**author_fields(row,user),"created_at":row["created_at"],"can_delete":can_delete_forum(row["author_id"],user)}

    def forum_post_row(conn, post_id):
        if "\x00" in post_id:
            raise HTTPException(404,"Forum post not found")
        row = conn.execute(FORUM_POST_SELECT + " WHERE p.id=?",(post_id,)).fetchone()
        if not row:
            raise HTTPException(404,"Forum post not found")
        return row

    @app.get("/api/forums")
    def forum_posts(request: Request, q: str = Query(default="",max_length=500), club_id: str = Query(default="",max_length=100), sort: Literal["newest","active"] = "newest"):
        """Return at most 100 matches; filters apply before the result limit."""
        user = optional_user(request)
        conditions,params = [],[]
        if re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]",q):
            raise HTTPException(422,"Search cannot contain control characters")
        if club_id:
            if "\x00" in club_id:
                raise HTTPException(404,"Club not found")
            store.record("clubs",club_id)
            conditions.append("p.club_id=?")
            params.append(club_id)
        if q.strip():
            # '!' escapes SQL LIKE wildcards, so '%' and '_' are literal text.
            # Club names live in JSON payloads; find their IDs in Python to keep
            # this query portable without searching unrelated JSON properties.
            query = q.strip().lower()
            escaped = query.replace("!","!!").replace("%","!%").replace("_","!_")
            matching_clubs = [club["id"] for club in store.records("clubs") if query in club["name"].lower()]
            text_condition = "(LOWER(p.title) LIKE ? ESCAPE '!' OR LOWER(p.body) LIKE ? ESCAPE '!'"
            params.extend([f"%{escaped}%",f"%{escaped}%"])
            if matching_clubs:
                text_condition += " OR p.club_id IN (" + ",".join("?" for _ in matching_clubs) + ")"
                params.extend(matching_clubs)
            conditions.append(text_condition+")")
        where = " WHERE " + " AND ".join(conditions) if conditions else ""
        order = "last_activity_at DESC,p.id DESC" if sort == "active" else "p.created_at DESC,p.id DESC"
        with store.connect() as conn:
            rows = conn.execute(FORUM_POST_SELECT+where+" ORDER BY "+order+" LIMIT 100",params).fetchall()
        return [public_forum_post(row,user) for row in rows]

    @app.get("/api/forums/{post_id}")
    def forum_thread(post_id: str,request: Request):
        user = optional_user(request)
        with store.connect() as conn:
            post = public_forum_post(forum_post_row(conn,post_id),user)
            rows = conn.execute(FORUM_COMMENT_SELECT + "WHERE c.post_id=? ORDER BY c.created_at,c.id LIMIT ?",(post_id,FORUM_COMMENT_LIMIT+1)).fetchall()
        if len(rows) > FORUM_COMMENT_LIMIT:
            raise HTTPException(409,"This thread exceeds the 1,000-comment display limit. Please contact an administrator.")
        return {**post,"comments":[public_forum_comment(row,user) for row in rows]}

    @app.post("/api/forums",status_code=201)
    def create_forum_post(body: ForumPostCreate,user=Depends(current_user)):
        post_id,created_at = str(uuid.uuid4()),now_iso()
        try:
            with store.connect() as conn:
                if not conn.execute("SELECT 1 FROM clubs WHERE id=?",(body.club_id,)).fetchone():
                    raise HTTPException(404,"Club not found")
                conn.execute("INSERT INTO forum_posts(id,club_id,author_id,title,body,created_at,updated_at) VALUES (?,?,?,?,?,?,?)",(post_id,body.club_id,user["id"],body.title,body.body,created_at,created_at))
                messaging.notify_post(conn,post_id,body.club_id,user["id"])
                post = public_forum_post(forum_post_row(conn,post_id),user)
        except store.IntegrityError:
            raise HTTPException(409,"The club or account changed. Refresh and try again.")
        return post

    @app.post("/api/forums/{post_id}/comments",status_code=201)
    def create_forum_comment(post_id: str,body: ForumCommentCreate,user=Depends(current_user)):
        comment_id,created_at = str(uuid.uuid4()),now_iso()
        try:
            with store.connect() as conn:
                # The same per-thread lock protects comments and deletion in
                # both stores, and makes the finite thread limit atomic.
                conn.lock("forum-post:"+post_id)
                forum_post_row(conn,post_id)
                count = conn.execute("SELECT COUNT(*) FROM forum_comments WHERE post_id=?",(post_id,)).fetchone()[0]
                if count >= FORUM_COMMENT_LIMIT:
                    raise HTTPException(409,"This thread has reached its 1,000-comment limit. Start a new post.")
                conn.execute("INSERT INTO forum_comments(id,post_id,author_id,body,created_at) VALUES (?,?,?,?,?)",(comment_id,post_id,user["id"],body.body,created_at))
                messaging.notify_comment(conn,post_id,comment_id,user["id"])
                row = conn.execute(FORUM_COMMENT_SELECT + "WHERE c.id=?",(comment_id,)).fetchone()
                comment = public_forum_comment(row,user)
        except store.IntegrityError:
            raise HTTPException(409,"The thread or account changed. Refresh and try again.")
        return comment

    @app.delete("/api/forums/{post_id}")
    def delete_forum_post(post_id: str,user=Depends(current_user)):
        with store.connect() as conn:
            conn.lock("forum-post:"+post_id)
            post = forum_post_row(conn,post_id)
            if not can_delete_forum(post["author_id"],user):
                raise HTTPException(403,"Only the author or an administrator can delete this post")
            conn.execute("DELETE FROM reports WHERE (kind='forum_post' AND target_id=?) OR (kind='forum_comment' AND target_id IN (SELECT id FROM forum_comments WHERE post_id=?))",(post_id,post_id))
            conn.execute("DELETE FROM forum_posts WHERE id=?",(post_id,))
        return {"ok":True}

    @app.delete("/api/forums/{post_id}/comments/{comment_id}")
    def delete_forum_comment(post_id: str,comment_id: str,user=Depends(current_user)):
        if "\x00" in comment_id:
            raise HTTPException(404,"Forum comment not found")
        with store.connect() as conn:
            conn.lock("forum-post:"+post_id)
            forum_post_row(conn,post_id)
            comment = conn.execute("SELECT author_id FROM forum_comments WHERE id=? AND post_id=?",(comment_id,post_id)).fetchone()
            if not comment:
                raise HTTPException(404,"Forum comment not found")
            if not can_delete_forum(comment["author_id"],user):
                raise HTTPException(403,"Only the author or an administrator can delete this comment")
            conn.execute("DELETE FROM reports WHERE kind='forum_comment' AND target_id=?",(comment_id,))
            conn.execute("DELETE FROM forum_comments WHERE id=? AND post_id=?",(comment_id,post_id))
        return {"ok":True}

    def search_clubs(q, campus, category, beginner):
        """Hard filters (campus, category, beginner, free) first, then the knowledge-graph search
        ranks what is left. Returns (clubs with score/explanation when searched, what was understood)."""
        all_clubs = store.records("clubs")
        constraints = parse_constraints(q, reference_day())
        records = [club for club in all_clubs if (not (campus or constraints["campus"]) or same_campus(club["campus"], campus or constraints["campus"])) and (not category or club["category"].casefold() == category.casefold()) and (beginner is None or club["beginner_friendly"] == beginner) and (not constraints["beginner"] or club["beginner_friendly"]) and (not constraints["free"] or bool(re.search(r"\b(free|none|no (?:dues|fee)|0(?:\.00)?)\b", club["membership_fee"].lower()))) ]
        understood = {"topics": [], "terms": [], "campus": campus or constraints["campus"] or "", "beginner": bool(beginner or constraints["beginner"]), "free": constraints["free"]}
        searcher = current_search(all_clubs)
        ranked = searcher.run(constraints["query"], allowed=[club["id"] for club in records])
        if ranked is None:
            records.sort(key=lambda club: (not club["featured"], club["name"]))
            return records, understood
        understood.update(searcher.interpretation(constraints["query"]))
        return [{**club, "score": score, "explanation": reason} for club, score, reason in ranked], understood

    @app.get("/api/clubs")
    def clubs(request: Request, q: str = Query(default="", max_length=500), campus: str = "", category: str = "", beginner: bool | None = None):
        user = optional_user(request)
        records, _ = search_clubs(q, campus, category, beginner)
        return [{**public_club(club, user), **({"score": club["score"], "explanation": club["explanation"]} if "score" in club else {})} for club in records]

    @app.get("/api/search/clubs")
    def club_search(request: Request, q: str = Query(default="", max_length=500), campus: str = "", category: str = "", beginner: bool | None = None):
        """Natural-language search: the ranked clubs, why each matched, and how the query was read."""
        user = optional_user(request)
        records, understood = search_clubs(q, campus, category, beginner)
        return {"clubs": [{**public_club(club, user), **({"score": club["score"], "explanation": club["explanation"]} if "score" in club else {})} for club in records],
                "understood": understood, "method": "Knowledge-graph search: campus topics, matching club text, and a personalized PageRank walk over related clubs."}

    @app.get("/api/clubs/{club_id}")
    def club_detail(club_id: str, request: Request):
        return public_club(store.record("clubs", club_id), optional_user(request))

    @app.get("/api/events")
    def events(q: str = Query(default="", max_length=500), campus: str = "", club_id: str = "", from_date: date | None = None, to_date: date | None = None):
        if from_date and to_date and from_date > to_date:
            raise HTTPException(422, "From date must not be after to date")
        all_events = store.records("events")
        constraints = parse_constraints(q, reference_day())
        start, end = from_date or constraints["start"], to_date or constraints["end"]
        def local_start(event):
            return datetime.fromisoformat(event["starts_at"]).astimezone(ZoneInfo("America/New_York"))
        records = [event for event in all_events if (not club_id or event["club_id"] == club_id) and (not (campus or constraints["campus"]) or same_campus(event["campus"],campus or constraints["campus"])) and (not start or local_start(event).date() >= start) and (not end or local_start(event).date() <= end) and (not constraints["after_time"] or local_start(event).time() >= constraints["after_time"]) and (not constraints["before_time"] or local_start(event).time() <= constraints["before_time"]) and (not constraints["beginner"] or event["beginner_friendly"]) and (not constraints["free"] or event["cost"] == 0)]
        topic = constraints["query"]
        if tokens(topic):
            scores = event_index.scores(all_events, topic)
            records = [event for event in records if scores.get(event["id"],0) >= 0.045]
            records.sort(key=lambda event: (-scores.get(event["id"],0),datetime.fromisoformat(event["starts_at"])))
        else:
            records.sort(key=lambda event: datetime.fromisoformat(event["starts_at"]))
        return records

    def is_live(event_id):
        return event_id.startswith("live-")

    def any_event(event_id):
        return store.live_record(event_id) if is_live(event_id) else store.record("events", event_id)

    @app.get("/api/cron/live-events")
    def cron_live_events(request: Request):
        """Refresh Rutgers events. Vercel Cron calls this with "Authorization: Bearer <CRON_SECRET>"."""
        if not cron_secret or not hmac.compare_digest(request.headers.get("authorization", ""), f"Bearer {cron_secret}"):
            raise HTTPException(404, "Not found")
        sync_live_events()
        state = store.live_state()
        return {"synced_at": state["synced_at"], "count": len(state["ids"]), "error": state.get("error") or None}

    @app.get("/api/live/status")
    def live_status():
        state = store.live_state()
        return {"synced_at": state["synced_at"] or None, "count": len(state["ids"]), "error": state.get("error") or None, "source": "Rutgers getINVOLVED and Rutgers Recreation, via Scarlet Sync", "source_url": live_events.ATTRIBUTION_URL}

    @app.get("/api/live/events")
    def live_event_list(q: str = Query(default="", max_length=500), campus: str = "", category: str = "", from_date: date | None = None, to_date: date | None = None):
        if from_date and to_date and from_date > to_date:
            raise HTTPException(422, "From date must not be after to date")
        eastern = ZoneInfo("America/New_York")
        today = datetime.now(eastern).date()
        constraints = parse_constraints(q, today)
        start, end = from_date or constraints["start"] or today, to_date or constraints["end"]
        wanted_campus = campus or constraints["campus"]
        topic = tokens(constraints["query"])
        def local_start(event):
            return datetime.fromisoformat(event["starts_at"]).astimezone(eastern)
        def matches(event):
            when = local_start(event)
            return ((not wanted_campus or (event["campus"] and same_campus(event["campus"], wanted_campus)))
                and (not category or event["category"].casefold() == category.casefold())
                and when.date() >= start and (not end or when.date() <= end)
                and (not constraints["after_time"] or when.time() >= constraints["after_time"])
                and (not constraints["before_time"] or when.time() <= constraints["before_time"])
                and (not constraints["free"] or event["cost"] == 0))
        records = [event for event in store.live_records() if matches(event)]
        if topic:
            # The feed has no descriptions, so search the fields it does carry.
            def score(event):
                return len(topic & tokens(" ".join((event["title"], event["club_name"], event["category"], event["location"], event["campus"])))) / len(topic)
            records = [event for event in records if score(event) > 0]
            records.sort(key=lambda event: (-score(event), event["starts_at"]))
        return records

    @app.get("/api/events/{event_id}")
    def event_detail(event_id: str):
        return any_event(event_id)

    @app.post("/api/clubs/{club_id}/faq")
    def faq(club_id: str, body: Question, request: Request):
        # Answers quote the profile verbatim, so they get the same contact redaction.
        return answer_faq(public_club(store.record("clubs",club_id), optional_user(request)), body.question)

    @app.get("/api/auth/me")
    def me(user=Depends(current_user)):
        return {**user, "managed_club_ids": owned_club_ids(user["id"])}

    @app.get("/api/auth/config")
    def auth_config():
        # The OAuth client ID is public by design; it only names this site to Google.
        return {"google_client_id": google_client_id or None, "allowed_domains": email_domains, "password_login": demo_mode}

    @app.post("/api/auth/google")
    def google_login(body: GoogleCredential, request: Request, response: Response):
        if not verify_google:
            raise HTTPException(503, "Google sign-in is not configured on this server")
        try:
            claims = verify_google(body.credential)
        except Exception as error:
            # The student sees a generic message; the server log says why (never the token itself).
            logger.warning("Google sign-in rejected: %s: %s", type(error).__name__, error)
            raise HTTPException(401, "Google sign-in could not be verified. Please try again.")
        email = str(claims.get("email", "")).strip().lower()
        domain = email.rsplit("@", 1)[-1] if "@" in email else ""
        if claims.get("iss") not in GOOGLE_ISSUERS or not claims.get("sub"):
            raise HTTPException(401, "Google sign-in could not be verified. Please try again.")
        # hd is set by Google only for Workspace accounts, so a personal Gmail can't pass.
        if not claims.get("email_verified") or domain not in email_domains or str(claims.get("hd", "")).lower() != domain:
            raise HTTPException(403, "Sign in with your Rutgers ScarletMail account (@" + email_domains[0] + ").")
        name = re.sub(r"\s+", " ", str(claims.get("given_name") or claims.get("name") or email.split("@")[0])).strip()[:80] or "Rutgers student"
        with store.connect() as conn:
            row = conn.execute("SELECT * FROM users WHERE google_sub=?", (claims["sub"],)).fetchone()
            if not row:
                row = conn.execute("SELECT * FROM users WHERE email=?", (email,)).fetchone()
                if row and row["google_sub"] and row["google_sub"] != claims["sub"]:
                    raise HTTPException(409, "This email is linked to a different Google account")
                if row:
                    conn.execute("UPDATE users SET google_sub=? WHERE id=?", (claims["sub"], row["id"]))
                else:
                    # No password: these accounts can only sign in through Google.
                    new_id = str(uuid.uuid4())
                    conn.execute("INSERT INTO users(id,email,password_hash,display_name,role,created_at,google_sub) VALUES (?,?,?,?,?,?,?)", (new_id, email, "", name, "student", now_iso(), claims["sub"]))
                    social.assign_netid(conn, new_id, email)
                row = conn.execute("SELECT * FROM users WHERE google_sub=?", (claims["sub"],)).fetchone()
            claim_club_invites(conn, row["id"], row["email"])
        old_token = request.cookies.get(COOKIE)
        if old_token:
            with store.connect() as conn:
                conn.execute("DELETE FROM sessions WHERE token_hash=?", (hashlib.sha256(old_token.encode()).hexdigest(),))
        start_session(response, row["id"])
        return account(row)

    def password_auth_enabled():
        # Email + password accounts exist only in local demo mode (shared demo logins,
        # tests). Public deployments sign in exclusively with ScarletMail through Google.
        if not demo_mode:
            raise HTTPException(403, "Sign in with your Rutgers ScarletMail Google account")

    @app.post("/api/auth/register")
    def register(body: Registration, response: Response):
        password_auth_enabled()
        if demo_mode and body.email in DEMO_ACCOUNTS:
            raise HTTPException(409,"This email is reserved for a local demo account")
        user_id = str(uuid.uuid4())
        try:
            with store.connect() as conn:
                conn.execute("INSERT INTO users(id,email,password_hash,display_name,role,created_at) VALUES (?,?,?,?,?,?)", (user_id,body.email,password_hash(body.password),body.display_name,"student",now_iso()))
                social.assign_netid(conn, user_id, body.email)
                claim_club_invites(conn, user_id, body.email)
                row = conn.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
        except store.IntegrityError:
            raise HTTPException(409, "An account with this email already exists")
        start_session(response,user_id)
        return account(row)

    @app.post("/api/auth/login")
    def login(body: Credentials, request: Request, response: Response):
        password_auth_enabled()
        with store.connect() as conn:
            row = conn.execute("SELECT * FROM users WHERE email=?", (body.email,)).fetchone()
        valid = check_password(body.password,row["password_hash"] if row else DUMMY_HASH)
        if not row or not valid:
            raise HTTPException(401, "Email or password is incorrect")
        old_token = request.cookies.get(COOKIE)
        if old_token:
            with store.connect() as conn:
                conn.execute("DELETE FROM sessions WHERE token_hash=?", (hashlib.sha256(old_token.encode()).hexdigest(),))
        with store.connect() as conn:
            claim_club_invites(conn, row["id"], row["email"])
        start_session(response,row["id"])
        return account(row)

    @app.post("/api/auth/logout")
    def logout(request: Request, response: Response):
        token = request.cookies.get(COOKIE)
        if token:
            with store.connect() as conn:
                conn.execute("DELETE FROM sessions WHERE token_hash=?", (hashlib.sha256(token.encode()).hexdigest(),))
        response.delete_cookie(COOKIE,path="/")
        return {"ok": True}

    @app.delete("/api/auth/me")
    def delete_me(response: Response, user=Depends(current_user)):
        with store.connect() as conn:
            conn.execute("DELETE FROM users WHERE id=?", (user["id"],))
        response.delete_cookie(COOKIE,path="/")
        return {"ok": True}

    @app.put("/api/profile")
    def profile(body: Profile, user=Depends(current_user)):
        updates = body.model_dump(exclude_none=True)
        if "interests" in updates:
            updates["interests"] = json.dumps(updates["interests"])
        if "onboarded" in updates:
            # Stored as 0/1: Postgres, unlike SQLite, rejects a boolean in an integer column.
            updates["onboarded"] = int(updates["onboarded"])
        if updates.get("username") == "":
            updates["username"] = None
        if updates.get("grad_year") == 0:
            updates["grad_year"] = None
        if updates:
            try:
                with store.connect() as conn:
                    if updates.get("username") and conn.execute("SELECT 1 FROM users WHERE username=? AND id<>?", (updates["username"], user["id"])).fetchone():
                        raise HTTPException(409, "That username is taken")
                    # Column names come exclusively from the validated model.
                    conn.execute("UPDATE users SET " + ",".join(f"{key}=?" for key in updates) + " WHERE id=?", (*updates.values(),user["id"]))
            except store.IntegrityError:
                raise HTTPException(409, "That username is taken")
        with store.connect() as conn:
            row = conn.execute("SELECT * FROM users WHERE id=?", (user["id"],)).fetchone()
        return account(row)

    @app.get("/api/saved")
    def saved(user=Depends(current_user)):
        with store.connect() as conn:
            live_ids = [r[0] for r in conn.execute("SELECT event_id FROM live_saves WHERE user_id=? ORDER BY event_id",(user["id"],))]
            return {"club_ids": [r[0] for r in conn.execute("SELECT club_id FROM follows WHERE user_id=? ORDER BY club_id",(user["id"],))], "event_ids": [r[0] for r in conn.execute("SELECT event_id FROM saves WHERE user_id=? ORDER BY event_id",(user["id"],))] + live_ids, "live_events": store.live_records(live_ids), "dismissed_ids": [r[0] for r in conn.execute("SELECT club_id FROM dismissals WHERE user_id=? ORDER BY club_id",(user["id"],))], "maybe_later_ids": [r[0] for r in conn.execute("SELECT club_id FROM bookmarks WHERE user_id=? ORDER BY club_id",(user["id"],))], "rsvps": {r[0]:r[1] for r in conn.execute("SELECT event_id,status FROM rsvps WHERE user_id=?",(user["id"],))}}

    @app.put("/api/profile/avatar")
    async def upload_avatar(request: Request, user=Depends(current_user)):
        data = await request.body()
        if len(data) > LOGO_MAX_BYTES:
            raise HTTPException(413, "Profile photos can be at most 1 MB")
        content_type = logo_type(data)
        if content_type not in AVATAR_TYPES:
            raise HTTPException(415, "Upload a PNG, JPEG, or WebP image")
        stamp = now_iso()
        with store.connect() as conn:
            conn.execute("INSERT INTO user_avatars VALUES (?,?,?,?) ON CONFLICT(user_id) DO UPDATE SET content_type=excluded.content_type,data=excluded.data,updated_at=excluded.updated_at", (user["id"], content_type, base64.b64encode(data).decode(), stamp))
            conn.execute("UPDATE users SET avatar_version=? WHERE id=?", (int(datetime.fromisoformat(stamp).timestamp()), user["id"]))
            row = conn.execute("SELECT * FROM users WHERE id=?", (user["id"],)).fetchone()
        return account(row)

    @app.delete("/api/profile/avatar")
    def delete_avatar(user=Depends(current_user)):
        with store.connect() as conn:
            conn.execute("DELETE FROM user_avatars WHERE user_id=?", (user["id"],))
            conn.execute("UPDATE users SET avatar_version=NULL WHERE id=?", (user["id"],))
            row = conn.execute("SELECT * FROM users WHERE id=?", (user["id"],)).fetchone()
        return account(row)

    @app.get("/api/users/{user_id}/avatar")
    def user_avatar(user_id: str, request: Request):
        viewer = optional_user(request)
        with store.connect() as conn:
            owner = conn.execute("SELECT id,profile_visibility FROM users WHERE id=?", (user_id,)).fetchone()
            row = conn.execute("SELECT content_type,data FROM user_avatars WHERE user_id=?", (user_id,)).fetchone() if can_see_profile(viewer, owner, conn) else None
        if not row:
            raise HTTPException(404, "No profile photo")
        return Response(base64.b64decode(row["data"]), media_type=row["content_type"], headers={
            # Private: a shared cache must never hand one student's photo to someone else.
            "Cache-Control": "private, max-age=31536000, immutable",
            "Content-Security-Policy": "default-src 'none'; img-src 'self'; style-src 'unsafe-inline'; sandbox",
        })

    @app.get("/api/users/{ref}")
    def student(ref: str, user=Depends(current_user)):
        """Anyone's profile page, by account id or NetID. A private one shows only the name, NetID,
        and managed clubs, unless you're friends. An old username link works for shared profiles."""
        by_id = club_payloads = None
        with store.connect() as conn:
            row = social.find_user(conn, ref)
            if not row and "-" not in ref:
                row = conn.execute("SELECT * FROM users WHERE username=?", (ref.lower().lstrip("@")[:31].replace("\x00", ""),)).fetchone()
                row = row if can_see_profile(user, row, conn) else None
            if not row:
                raise HTTPException(404, "No student has that NetID")
            me, them = user["id"], row["id"]
            shared = can_see_profile(user, row, conn)
            relation = "self" if me == them else social.relation(conn, me, them)
            club_payloads = [json.loads(r[0]) for r in conn.execute("SELECT c.payload FROM clubs c JOIN officers o ON o.club_id=c.id WHERE o.user_id=? ORDER BY c.id", (them,))]
            details = student_profile(row) if shared else {"id": them, "netid": row["netid"], "display_name": row["display_name"], "username": None, "major": "", "grad_year": None, "campus": "", "bio": "", "interests": [], "avatar_url": None}
            posts = conn.execute(FORUM_POST_SELECT + " WHERE p.author_id=? ORDER BY p.created_at DESC,p.id DESC LIMIT 5", (them,)).fetchall() if shared else []
            # Follows are for friends only, whatever the profile setting.
            followed = [r[0] for r in conn.execute("SELECT club_id FROM follows WHERE user_id=? ORDER BY created_at DESC,club_id", (them,))] if relation in ("friends", "self") else None
            friend_count = len(social.friend_ids(conn, them)) if shared else None
            can_message = messaging.can_message(conn, me, row)
            blocked = messaging.has_blocked(conn, me, them)
        by_id = {club["id"]: club for club in store.records("clubs")} if followed else {}
        return {**details, "shared": shared, "is_self": me == them, "relation": relation, "can_message": can_message, "blocked": blocked, "friend_count": friend_count,
                "managed_clubs": [{key: club.get(key) for key in ("id", "name", "category", "color", "logo_url")} for club in club_payloads],
                "following": [public_club(by_id[c], user) for c in followed if c in by_id] if followed is not None else None,
                "posts": [{"id": r["id"], "title": r["title"], "club_name": json.loads(r["club_payload"])["name"], "created_at": r["created_at"]} for r in posts]}

    @app.get("/api/profile/summary")
    def profile_summary(user=Depends(current_user)):
        """Everything on the signed-in student's own profile page, in one request."""
        by_id = {club["id"]: club for club in store.records("clubs")}
        with store.connect() as conn:
            followed = [r[0] for r in conn.execute("SELECT club_id FROM follows WHERE user_id=?", (user["id"],))]
            later = [r[0] for r in conn.execute("SELECT club_id FROM bookmarks WHERE user_id=?", (user["id"],))]
            rsvps = {r[0]: r[1] for r in conn.execute("SELECT event_id,status FROM rsvps WHERE user_id=?", (user["id"],))}
            saved_ids = [r[0] for r in conn.execute("SELECT event_id FROM saves WHERE user_id=?", (user["id"],))]
            live_ids = [r[0] for r in conn.execute("SELECT event_id FROM live_saves WHERE user_id=?", (user["id"],))]
            event_rows = {r[0]: json.loads(r[1]) for r in conn.execute("SELECT id,payload FROM events WHERE id IN (SELECT event_id FROM rsvps WHERE user_id=? UNION SELECT event_id FROM saves WHERE user_id=?)", (user["id"], user["id"]))}
            posts = conn.execute(FORUM_POST_SELECT + " WHERE p.author_id=? ORDER BY p.created_at DESC LIMIT 30", (user["id"],)).fetchall()
            comments = conn.execute("SELECT c.id,c.post_id,c.body,c.created_at,p.title AS post_title,p.club_id FROM forum_comments c JOIN forum_posts p ON p.id=c.post_id WHERE c.author_id=? ORDER BY c.created_at DESC LIMIT 30", (user["id"],)).fetchall()
        clubs = lambda ids: sorted((public_club(by_id[i], user) for i in ids if i in by_id), key=lambda c: c["name"].casefold())
        events = [{**event, "rsvp": rsvps.get(event_id), "saved": event_id in saved_ids} for event_id, event in event_rows.items()]
        events += [{**event, "rsvp": None, "saved": True} for event in store.live_records(live_ids)]
        events.sort(key=lambda e: e["starts_at"])
        activity = [{"kind": "post", "id": r["id"], "post_id": r["id"], "title": r["title"], "club_id": r["club_id"], "club_name": json.loads(r["club_payload"])["name"], "created_at": r["created_at"], "comment_count": r["comment_count"]} for r in posts]
        activity += [{"kind": "comment", "id": r["id"], "post_id": r["post_id"], "title": r["post_title"], "club_id": r["club_id"], "club_name": by_id.get(r["club_id"], {}).get("name", ""), "created_at": r["created_at"], "excerpt": r["body"][:160]} for r in comments]
        activity.sort(key=lambda a: a["created_at"], reverse=True)
        return {
            "stats": {"clubs": len(followed), "events_going": sum(1 for s in rsvps.values() if s == "going"), "saved": len(later) + len(saved_ids) + len(live_ids), "posts": len(posts) + len(comments)},
            "clubs": clubs(followed), "later": clubs(later), "events": events, "activity": activity[:30],
        }

    @app.get("/api/announcements")
    def announcements(user=Depends(current_user), limit: int = Query(default=8, ge=1, le=30)):
        """Forum posts written by a club's own owners, from clubs this student follows."""
        with store.connect() as conn:
            rows = conn.execute(FORUM_POST_SELECT + " JOIN officers o ON o.user_id=p.author_id AND o.club_id=p.club_id JOIN follows f ON f.club_id=p.club_id AND f.user_id=? ORDER BY p.created_at DESC,p.id DESC LIMIT ?", (user["id"], limit)).fetchall()
        return [public_forum_post(row, user) for row in rows]

    def toggle(table, column, item_id, user_id):
        assert (table,column) in (("follows","club_id"),("bookmarks","club_id"),("dismissals","club_id"),("saves","event_id"),("live_saves","event_id"))
        with store.connect() as conn:
            # Serializes a concurrent double-click toggle of the same item.
            conn.lock(f"{table}:{user_id}:{item_id}")
            exists = conn.execute(f"SELECT 1 FROM {table} WHERE user_id=? AND {column}=?",(user_id,item_id)).fetchone()
            if exists:
                conn.execute(f"DELETE FROM {table} WHERE user_id=? AND {column}=?",(user_id,item_id))
            elif table == "follows":
                conn.execute("INSERT INTO follows(user_id,club_id,created_at) VALUES (?,?,?)",(user_id,item_id,now_iso()))
            else:
                conn.execute(f"INSERT INTO {table}(user_id,{column}) VALUES (?,?)",(user_id,item_id))
        return not bool(exists)

    @app.post("/api/clubs/{club_id}/follow")
    def follow(club_id: str, user=Depends(current_user)):
        store.record("clubs",club_id)
        return {"following": toggle("follows","club_id",club_id,user["id"])}

    @app.post("/api/clubs/{club_id}/dismiss")
    def dismiss(club_id: str, user=Depends(current_user)):
        store.record("clubs",club_id)
        return {"dismissed": toggle("dismissals","club_id",club_id,user["id"])}

    @app.post("/api/clubs/{club_id}/bookmark")
    def bookmark(club_id: str, user=Depends(current_user)):
        store.record("clubs",club_id)
        return {"bookmarked": toggle("bookmarks","club_id",club_id,user["id"])}

    @app.post("/api/events/{event_id}/save")
    def save(event_id: str, user=Depends(current_user)):
        any_event(event_id)
        return {"saved": toggle("live_saves" if is_live(event_id) else "saves","event_id",event_id,user["id"])}

    @app.post("/api/events/{event_id}/rsvp")
    def rsvp(event_id: str, body: RSVP, user=Depends(current_user)):
        if is_live(event_id):
            raise HTTPException(409,"RSVP for this event on getINVOLVED")
        event = store.record("events",event_id)
        if event["status"] == "cancelled" and body.status != "none":
            raise HTTPException(409,"This event is cancelled")
        with store.connect() as conn:
            if body.status == "none":
                conn.execute("DELETE FROM rsvps WHERE user_id=? AND event_id=?",(user["id"],event_id))
            else:
                conn.execute("INSERT INTO rsvps VALUES (?,?,?) ON CONFLICT(user_id,event_id) DO UPDATE SET status=excluded.status",(user["id"],event_id,body.status))
        return {"status": body.status}

    @app.get("/api/recommendations")
    def recommendations(request: Request, limit: int = Query(default=8,ge=1,le=24)):
        user = optional_user(request)
        records = store.records("clubs")
        dismissed, followed = set(), set()
        query = ""
        if user:
            query = " ".join(user["interests"]) + " " + user["goals"] + " " + user["major"]
            with store.connect() as conn:
                dismissed = {r[0] for r in conn.execute("SELECT club_id FROM dismissals WHERE user_id=?",(user["id"],))}
                followed = {r[0] for r in conn.execute("SELECT club_id FROM follows WHERE user_id=?",(user["id"],))}
            # Following affects the private vector only, never public popularity.
            query += " " + " ".join(" ".join(c["interests"]) for c in records if c["id"] in followed)
        has_profile = bool(tokens(query))
        scores = club_index.scores(records,query) if has_profile else {c["id"]: 0.05 for c in records}
        candidates = [c for c in records if c["id"] not in dismissed]
        selected, categories = [], defaultdict(int)
        while candidates and len(selected) < limit:
            def utility(club):
                campus_bonus = 0.08 if user and user["campus"] and same_campus(club["campus"],user["campus"]) else 0
                # Soft category penalty prevents a single category dominating.
                return scores.get(club["id"],0) + campus_bonus + (0.02 if club["beginner_friendly"] else 0) - 0.075*categories[club["category"]]
            best = max(candidates,key=lambda c:(utility(c),c["name"]))
            overlap = [interest for interest in (user["interests"] if user else []) if tokens(interest) & tokens(" ".join(best["interests"]) + " " + best["category"])]
            reasons = []
            major_match = bool(user and user["major"] and tokens(user["major"]) & tokens(" ".join(best["interests"]) + " " + best["category"] + " " + best["name"] + " " + best["description"]))
            if overlap:
                reasons.append("Matches your interests in " + ", ".join(overlap[:2]))
            elif major_match:
                reasons.append("Connects to your major, " + user["major"])
            elif has_profile and scores.get(best["id"],0) >= 0.045:
                reasons.append("Related to your interests and goals in the local text model")
            elif has_profile:
                reasons.append("An exploratory option to broaden your suggestions")
            else:
                reasons.append("A starting point from the club directory")
            if user and user["campus"] and same_campus(best["campus"],user["campus"]):
                reasons.append("meets on your selected campus")
            if best["beginner_friendly"]:
                reasons.append("welcomes beginners")
            selected.append({**public_club(best,user),"score":round(scores.get(best["id"],0),4),"explanation":"; ".join(reasons) + ". Category variety also influences the order."})
            categories[best["category"]] += 1
            candidates.remove(best)
        return {"clubs":selected,"method":"Local TF-IDF + LSA similarity, explicit interests and goals, campus preference, and category diversity. Scores are similarities, not probabilities." if has_profile else "Cold start: a varied mix of clubs. Add interests to personalize."}

    graph_state = {"fingerprint": None, "graph": None, "search": None}
    graph_lock = threading.RLock()

    def current_graph(clubs):
        """The club graph for this catalog: memory, else Supabase, else rebuilt and stored."""
        fingerprint = club_graph.fingerprint(clubs)
        with graph_lock:
            if graph_state["fingerprint"] != fingerprint:
                stored_fingerprint, edges = store.load_graph()
                if stored_fingerprint != fingerprint:
                    edges = club_graph.build_edges(clubs)
                    graph = club_graph.ClubGraph(edges)
                    store.save_graph(edges, fingerprint, graph.stats())
                else:
                    graph = club_graph.ClubGraph(edges)
                graph_state.update(fingerprint=fingerprint, graph=graph, search=None)
            return graph_state["graph"]

    def current_search(clubs):
        """The search index for this catalog, rebuilt alongside the graph."""
        with graph_lock:
            graph = current_graph(clubs)
            if graph_state["search"] is None:
                graph_state["search"] = club_graph.ClubSearch(graph, clubs)
            return graph_state["search"]

    def cofollow_counts():
        # Only aggregate pair counts leave the database; nobody's follow list does.
        with store.connect() as conn:
            rows = conn.execute("SELECT a.club_id, b.club_id, COUNT(*) FROM follows a JOIN follows b ON a.user_id=b.user_id AND a.club_id<b.club_id GROUP BY a.club_id, b.club_id HAVING COUNT(*)>=?", (club_graph.MIN_COFOLLOW,)).fetchall()
        return [(r[0], r[1], int(r[2])) for r in rows]

    @app.get("/api/for-you")
    def for_you(request: Request, limit: int = Query(default=24, ge=1, le=60)):
        user = optional_user(request)
        clubs = store.records("clubs")
        graph = current_graph(clubs)
        picked, method = [], "cold_start"
        if user:
            with store.connect() as conn:
                follows = [r[0] for r in conn.execute("SELECT club_id FROM follows WHERE user_id=?", (user["id"],))]
                bookmarks = [r[0] for r in conn.execute("SELECT club_id FROM bookmarks WHERE user_id=?", (user["id"],))]
                dismissed = [r[0] for r in conn.execute("SELECT club_id FROM dismissals WHERE user_id=?", (user["id"],))]
            profile_text = " ".join([*user["interests"], user["major"], user["goals"]]).strip()
            text_scores = club_index.scores(clubs, profile_text) if tokens(profile_text) else {}
            picked, method = club_graph.recommend(graph, clubs, follows=follows, bookmarks=bookmarks, dismissed=dismissed, interests=user["interests"], major=user["major"], text_scores=text_scores, cofollow=cofollow_counts(), limit=limit)
        notes = {
            "graph": "Personalized PageRank over the club graph: walks out from clubs you follow or saved and the topics in your interests and major. Passed clubs push their neighbours down.",
            "cold_start": "Nothing to start from yet. Sign in, pick interests or a major, or follow a few clubs, and For you fills up.",
        }
        return {"clubs": [{**public_club(c, user), "score": c["score"], "explanation": c["explanation"], "reasons": c["reasons"], "tags": c["tags"]} for c in picked], "method": method, "note": notes[method], "graph": graph.stats()}

    @app.post("/api/reports")
    def reports(body: Report,user=Depends(current_user)):
        with store.connect() as conn:
            if body.kind == "forum_post":
                forum_post_row(conn,body.target_id)
            elif body.kind == "forum_comment":
                if "\x00" in body.target_id or not conn.execute("SELECT 1 FROM forum_comments WHERE id=?",(body.target_id,)).fetchone():
                    raise HTTPException(404,"Forum comment not found")
            elif body.kind == "conversation":
                messaging.participant(conn,body.target_id,user["id"])
            elif body.kind == "profile":
                if "\x00" in body.target_id or not conn.execute("SELECT 1 FROM users WHERE id=?",(body.target_id,)).fetchone():
                    raise HTTPException(404,"Student not found")
            else:
                any_event(body.target_id) if body.kind == "event" else store.record("clubs",body.target_id)
            conn.execute("INSERT INTO reports VALUES (?,?,?,?,?,?)",(str(uuid.uuid4()),user["id"],body.kind,body.target_id,body.reason,now_iso()))
        return {"ok":True}

    def manager_list(conn, club_id, user):
        rows = conn.execute("SELECT u.* FROM users u JOIN officers o ON o.user_id=u.id WHERE o.club_id=? ORDER BY u.display_name,u.id", (club_id,)).fetchall()
        pending = [r[0] for r in conn.execute("SELECT email FROM club_owner_invites WHERE club_id=? ORDER BY email", (club_id,))]
        domain = "@" + email_domains[0]
        return {"managers": [{**student_card(row, user, conn), "is_you": row["id"] == user["id"]} for row in rows],
                # Not signed in yet: they become managers the first time they do.
                "pending": [{"netid": email[:-len(domain)] if email.endswith(domain) else email} for email in pending]}

    def club_for_managers(club_id, user):
        club_id = club_id.replace("\x00", "")
        store.record("clubs", club_id)
        officer_scope(user, club_id)
        return club_id

    @app.get("/api/officer/clubs/{club_id}/managers")
    def list_managers(club_id: str, user=Depends(officer)):
        club_id = club_for_managers(club_id, user)
        with store.connect() as conn:
            return manager_list(conn, club_id, user)

    @app.post("/api/officer/clubs/{club_id}/managers", status_code=201)
    def add_manager(club_id: str, body: ManagerInput, user=Depends(officer)):
        """Add a manager by NetID. Without an account yet, they become one on first sign-in."""
        club_id = club_for_managers(club_id, user)
        with store.connect() as conn:
            conn.lock("managers:" + club_id)
            row = conn.execute("SELECT * FROM users WHERE netid=?", (body.netid,)).fetchone()
            if row:
                if conn.execute("SELECT 1 FROM officers WHERE user_id=? AND club_id=?", (row["id"], club_id)).fetchone():
                    raise HTTPException(409, f"{row['display_name']} already manages this club")
                conn.execute("INSERT INTO officers(user_id,club_id) VALUES (?,?)", (row["id"], club_id))
                messaging.notify(conn, [row["id"]], "manager_added", actor_id=user["id"], club_id=club_id)
            else:
                conn.execute("INSERT INTO club_owner_invites(email,club_id,created_at) VALUES (?,?,?) ON CONFLICT DO NOTHING", (f"{body.netid}@{email_domains[0]}", club_id, now_iso()))
            return manager_list(conn, club_id, user)

    @app.delete("/api/officer/clubs/{club_id}/managers/{netid}")
    def remove_manager(club_id: str, netid: str, user=Depends(officer)):
        """Remove a manager or a pending one, including yourself. Managers are trusted with this."""
        club_id = club_for_managers(club_id, user)
        netid = netid.strip().lower().lstrip("@")[:60].replace("\x00", "")
        with store.connect() as conn:
            conn.lock("managers:" + club_id)
            row = conn.execute("SELECT id FROM users WHERE netid=?", (netid,)).fetchone()
            if row:
                conn.execute("DELETE FROM officers WHERE user_id=? AND club_id=?", (row["id"], club_id))
            conn.execute("DELETE FROM club_owner_invites WHERE club_id=? AND (email=? OR email=?)", (club_id, f"{netid}@{email_domains[0]}", netid))
            left = {"removed_self": bool(row and row["id"] == user["id"])}
            if left["removed_self"] and user["role"] != "admin":
                return {**left, "managers": [], "pending": []}
            return {**left, **manager_list(conn, club_id, user)}

    @app.get("/api/officer/clubs")
    def officer_clubs(user=Depends(officer)):
        ids = set(owned_club_ids(user["id"]))
        # Admins see every club, with the ones they own listed first.
        clubs = [club for club in store.records("clubs") if user["role"] == "admin" or club["id"] in ids]
        return sorted(clubs, key=lambda club: (club["id"] not in ids, club["name"].casefold()))

    def persist_event(event, creating=False, notice=None, actor_id=None):
        start = datetime.fromisoformat(event["starts_at"]).astimezone(timezone.utc).isoformat()
        try:
            with store.connect() as conn:
                if creating:
                    conn.execute("INSERT INTO events VALUES (?,?,?,?,?)",(event["id"],event["club_id"],event["title"].strip().casefold(),start,json.dumps(event)))
                else:
                    conn.execute("UPDATE events SET club_id=?,title_key=?,starts_at=?,payload=? WHERE id=?",(event["club_id"],event["title"].strip().casefold(),start,json.dumps(event),event["id"]))
                if notice:
                    messaging.notify_event(conn,event,notice,actor_id)
        except store.IntegrityError:
            raise HTTPException(409,"An event with the same club, title and start time already exists")
        return event

    @app.post("/api/officer/events")
    def create_event(body: EventCreate,user=Depends(officer)):
        club = store.record("clubs",body.club_id)
        officer_scope(user,body.club_id)
        event_id = str(uuid.uuid4())
        event = {**body.model_dump(mode="json"),"id":event_id,"club_name":club["name"],"source_url":f"/events/{event_id}","updated_at":now_iso(),"status":"scheduled","is_demo":bool(demo_mode)}
        return persist_event(event,creating=True,notice="event_new",actor_id=user["id"])

    @app.patch("/api/officer/events/{event_id}")
    def update_event(event_id: str,body: EventPatch,user=Depends(officer)):
        event = store.record("events",event_id)
        officer_scope(user,event["club_id"])
        updates = body.model_dump(mode="json",exclude_none=True)
        if "club_id" in updates:
            officer_scope(user,updates["club_id"])
        merged = {**event,**updates}
        try:
            validated = EventCreate.model_validate({key:merged[key] for key in EventCreate.model_fields}).model_dump(mode="json")
        except ValueError as exc:
            raise HTTPException(422,str(exc))
        merged.update(validated)
        merged["club_name"] = store.record("clubs",merged["club_id"])["name"]
        merged["updated_at"] = now_iso()
        changed = event["status"] != merged["status"]
        notice = "event_cancelled" if changed and merged["status"] == "cancelled" else "event_back" if changed else "event_changed" if any(event.get(k) != merged.get(k) for k in ("starts_at","location")) else None
        return persist_event(merged,notice=notice,actor_id=user["id"])

    @app.put("/api/officer/clubs/{club_id}")
    def update_club(club_id: str,body: ClubPatch,user=Depends(officer)):
        club = store.record("clubs",club_id)
        officer_scope(user,club_id)
        updates = body.model_dump(mode="json",exclude_none=True)
        club.update(updates)
        if club.get("verification") == "unclaimed":
            # Once its owners edit it, the profile is theirs rather than a copy from The Arc.
            club["verification"] = "verified"
        # Keep generic factual FAQs consistent with edited structured fields.
        # The resulting passages are stored publicly and then retrieved verbatim.
        # Specialized equipment/safety/other FAQs are preserved.
        suffix = " This is demonstration data; no real meeting or membership is advertised." if club["verification"] == "demo" else ""
        groups = []
        if {"meeting_schedule","location","campus"} & updates.keys():
            groups.append((lambda question: bool(re.search(r"\b(meet|meeting|meetings|schedule)\b",question,re.I)), "When and where do you meet?", f"Meeting schedule: {club['meeting_schedule']}. Location: {club['location']}, {club['campus']}." + suffix))
        if "membership_fee" in updates:
            groups.append((lambda question: bool(re.search(r"\b(cost|fee|fees|dues)\b",question,re.I) and re.search(r"\b(membership|member|join|dues)\b",question,re.I)), "How much does membership cost?", f"Membership fee: {club['membership_fee']}." + suffix))
        if {"eligibility","beginner_friendly"} & updates.keys():
            groups.append((lambda question: bool(re.search(r"\b(eligibility|eligible|who|beginners|beginner|experience)\b",question,re.I)), "Who can join, and is the club beginner friendly?", f"Eligibility: {club['eligibility']}. Beginner-friendly: {'Yes' if club['beginner_friendly'] else 'No'}." + suffix))
        for matches,question,answer in groups:
            found = False
            for faq in club["faqs"]:
                if matches(faq["question"]):
                    faq["answer"] = answer
                    found = True
            if not found:
                club["faqs"].append({"question":question,"answer":answer})
        club["updated_at"] = now_iso()
        with store.connect() as conn:
            conn.execute("UPDATE clubs SET payload=? WHERE id=?",(json.dumps(club),club_id))
            # Keep event labels consistent after an authorized club rename.
            for row in conn.execute("SELECT id,payload FROM events WHERE club_id=?",(club_id,)).fetchall():
                event = json.loads(row["payload"])
                event["club_name"] = club["name"]
                conn.execute("UPDATE events SET payload=? WHERE id=?",(json.dumps(event),row["id"]))
        store.forget_catalog()
        return club

    def save_club(club):
        club["updated_at"] = now_iso()
        with store.connect() as conn:
            conn.execute("UPDATE clubs SET payload=? WHERE id=?",(json.dumps(club),club["id"]))
        store.forget_catalog()
        return club

    @app.put("/api/officer/clubs/{club_id}/logo")
    async def upload_logo(club_id: str, request: Request, user=Depends(officer)):
        club = store.record("clubs",club_id)
        officer_scope(user,club_id)
        data = await request.body()
        if len(data) > LOGO_MAX_BYTES:
            raise HTTPException(413,"Logos can be at most 1 MB")
        content_type = logo_type(data)
        if not content_type:
            raise HTTPException(415,"Upload a PNG, JPEG, WebP, or GIF image")
        stamp = now_iso()
        with store.connect() as conn:
            conn.execute("INSERT INTO club_logos VALUES (?,?,?,?) ON CONFLICT(club_id) DO UPDATE SET content_type=excluded.content_type,data=excluded.data,updated_at=excluded.updated_at",(club_id,content_type,base64.b64encode(data).decode(),stamp))
        # The version in the URL lets browsers cache a logo until it changes.
        club["logo_url"] = f"/api/clubs/{club_id}/logo?v={int(datetime.fromisoformat(stamp).timestamp())}"
        return save_club(club)

    @app.delete("/api/officer/clubs/{club_id}/logo")
    def delete_logo(club_id: str, user=Depends(officer)):
        club = store.record("clubs",club_id)
        officer_scope(user,club_id)
        with store.connect() as conn:
            conn.execute("DELETE FROM club_logos WHERE club_id=?",(club_id,))
        club.pop("logo_url",None)
        return save_club(club)

    @app.get("/api/clubs/{club_id}/logo")
    def club_logo(club_id: str):
        with store.connect() as conn:
            row = conn.execute("SELECT content_type,data FROM club_logos WHERE club_id=?",(club_id,)).fetchone()
        if not row:
            raise HTTPException(404,"This club has no logo")
        return Response(base64.b64decode(row["data"]), media_type=row["content_type"], headers={
            "Cache-Control": "public, max-age=31536000, immutable",
            # Served as a plain image only: nothing in it may run if opened directly.
            "Content-Security-Policy": "default-src 'none'; img-src 'self'; style-src 'unsafe-inline'; sandbox",
        })

    @app.get("/api/officer/analytics")
    def analytics(user=Depends(officer)):
        clubs = officer_clubs(user)
        counts = []
        with store.connect() as conn:
            for club in clubs:
                club_id = club["id"]
                follows = conn.execute("SELECT COUNT(*) FROM follows WHERE club_id=?",(club_id,)).fetchone()[0]
                saves = conn.execute("SELECT COUNT(*) FROM saves s JOIN events e ON s.event_id=e.id WHERE e.club_id=?",(club_id,)).fetchone()[0]
                rsvps = conn.execute("SELECT COUNT(*) FROM rsvps r JOIN events e ON r.event_id=e.id WHERE e.club_id=?",(club_id,)).fetchone()[0]
                events = conn.execute("SELECT COUNT(*) FROM events WHERE club_id=?",(club_id,)).fetchone()[0]
                counts.append({"club_id":club_id,"name":club["name"],"follows":follows,"saved_events":saves,"rsvps":rsvps,"events":events})
        return {"clubs":counts,"note":"Aggregate actions in this local database only. RSVPs are stated intent, not verified attendance. Demo activity is synthetic; no student identities are exposed."}

    @app.get("/api/events/{event_id}/calendar")
    def calendar(event_id: str):
        event = any_event(event_id)
        def escape(value):
            return str(value).replace("\\","\\\\").replace("\r","").replace("\n","\\n").replace(";","\\;").replace(",","\\,")
        def stamp(value):
            return datetime.fromisoformat(value).astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        lines = ["BEGIN:VCALENDAR","VERSION:2.0","PRODID:-//BetterGetInvolved//Demo Events//EN","CALSCALE:GREGORIAN","METHOD:PUBLISH","BEGIN:VEVENT",f"UID:{escape(event['id'])}@bettergetinvolved.local",f"DTSTAMP:{stamp(event['updated_at'])}",f"DTSTART:{stamp(event['starts_at'])}",*([f"DTEND:{stamp(event['ends_at'])}"] if event.get('ends_at') else []),f"SUMMARY:{escape(event['title'])}",f"DESCRIPTION:{escape(('DEMO EVENT — ' if event['is_demo'] else '') + (event['description'] or ('Hosted by ' + event['club_name'] + '. Details: ' + event['source_url'])))}",f"LOCATION:{escape(', '.join(part for part in (event['location'], event['campus']) if part))}",f"STATUS:{'CANCELLED' if event['status']=='cancelled' else 'CONFIRMED'}","END:VEVENT","END:VCALENDAR"]
        folded = []
        for line in lines:
            chunk = ""
            for char in line:
                if len((chunk+char).encode()) > 73:
                    folded.append(chunk)
                    chunk = " "
                chunk += char
            folded.append(chunk)
        return Response("\r\n".join(folded)+"\r\n",media_type="text/calendar",headers={"Content-Disposition":f'attachment; filename="event-{event_id}.ics"'})

    messaging.register(app, store, current_user, optional_user, student_card)
    social.register(app, store, current_user, student_card, public_club, messaging.notify, messaging.is_blocked)
    return app


app = create_app()
