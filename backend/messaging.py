"""Direct messages, questions to club managers, notifications, and blocking.

A conversation is either "direct" (two students) or "club" (one student and whoever manages the
club right now). Reading always goes through `participant`, so a conversation that isn't yours is
indistinguishable from one that doesn't exist. Site admins get no special access.
"""

import json
import re
import uuid
from datetime import datetime, timedelta, timezone

from fastapi import Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, field_validator

from . import push

MESSAGE_SCHEMA = """
CREATE TABLE IF NOT EXISTS conversations(id TEXT PRIMARY KEY, kind TEXT NOT NULL CHECK(kind IN ('direct','club','group')), club_id TEXT REFERENCES clubs(id) ON DELETE CASCADE, starter_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE, other_id TEXT REFERENCES users(id) ON DELETE CASCADE, pair_key TEXT NOT NULL UNIQUE, name TEXT, created_at TEXT NOT NULL, last_message_at TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS conversations_starter_idx ON conversations(starter_id,last_message_at);
CREATE INDEX IF NOT EXISTS conversations_other_idx ON conversations(other_id,last_message_at);
CREATE INDEX IF NOT EXISTS conversations_club_idx ON conversations(club_id,last_message_at);
CREATE TABLE IF NOT EXISTS conversation_members(conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE, user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE, added_by TEXT, joined_at TEXT NOT NULL, PRIMARY KEY(conversation_id,user_id));
CREATE INDEX IF NOT EXISTS conversation_members_user_idx ON conversation_members(user_id);
CREATE TABLE IF NOT EXISTS messages(id TEXT PRIMARY KEY, conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE, author_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE, as_club INTEGER NOT NULL DEFAULT 0, body TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS messages_thread_idx ON messages(conversation_id,created_at);
CREATE INDEX IF NOT EXISTS messages_author_idx ON messages(author_id);
CREATE TABLE IF NOT EXISTS conversation_reads(conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE, user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE, read_at TEXT NOT NULL, PRIMARY KEY(conversation_id,user_id));
CREATE TABLE IF NOT EXISTS user_blocks(blocker_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE, blocked_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE, created_at TEXT NOT NULL, PRIMARY KEY(blocker_id,blocked_id));
CREATE TABLE IF NOT EXISTS notifications(id TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE, kind TEXT NOT NULL, actor_id TEXT REFERENCES users(id) ON DELETE CASCADE, club_id TEXT REFERENCES clubs(id) ON DELETE CASCADE, post_id TEXT REFERENCES forum_posts(id) ON DELETE CASCADE, comment_id TEXT REFERENCES forum_comments(id) ON DELETE CASCADE, event_id TEXT REFERENCES events(id) ON DELETE CASCADE, created_at TEXT NOT NULL, read_at TEXT);
CREATE INDEX IF NOT EXISTS notifications_user_idx ON notifications(user_id,created_at);
"""

MESSAGE_MAX = 2000
THREAD_LIMIT = 200  # newest messages shown in one conversation
NEW_DIRECT_PER_DAY = 20
CLUB_UNANSWERED_MAX = 5
NOTIFICATION_LIMIT = 50
GROUP_MAX = 20  # members, including whoever started it
NEW_GROUPS_PER_DAY = 10

# Conversations this user takes part in: their own, or their clubs' questions from other students.
MINE = "(c.starter_id=? OR c.other_id=? OR (c.kind='club' AND c.club_id IN (SELECT club_id FROM officers WHERE user_id=?)) OR (c.kind='group' AND c.id IN (SELECT conversation_id FROM conversation_members WHERE user_id=?)))"
MINE_ARGS = 4
# A message is unread for someone on the other side of the conversation. Managers of one club are
# on the same side, so a colleague's reply isn't unread.
INCOMING = "((c.kind IN ('direct','group') AND m.author_id<>?) OR (c.kind='club' AND ((c.starter_id=? AND m.as_club=1) OR (c.starter_id<>? AND m.as_club=0))))"


def now_iso():
    # Always six decimals: these strings are compared as text.
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


class MessageInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    body: str = Field(min_length=1, max_length=MESSAGE_MAX)

    @field_validator("body")
    @classmethod
    def plain_text(cls, value):
        if re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", value):
            raise ValueError("Messages cannot contain control characters")
        try:
            value.encode("utf-8")
        except UnicodeEncodeError:
            raise ValueError("Messages must contain valid Unicode")
        return value


class DirectInput(MessageInput):
    user_id: str = Field(min_length=1, max_length=100)


class ClubQuestion(MessageInput):
    club_id: str = Field(min_length=1, max_length=100)


class GroupInput(MessageInput):
    # A group started by adding people to a direct message begins without a message.
    body: str = Field(default="", max_length=MESSAGE_MAX)
    members: list[str] = Field(min_length=2, max_length=GROUP_MAX - 1)
    name: str | None = Field(default=None, max_length=60)


class AddMembers(BaseModel):
    model_config = ConfigDict(extra="forbid")
    members: list[str] = Field(min_length=1, max_length=GROUP_MAX - 1)


class GroupName(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    name: str = Field(default="", max_length=60)


class ReadNotifications(BaseModel):
    model_config = ConfigDict(extra="forbid")
    # None marks everything read.
    id: str | None = Field(default=None, max_length=100)


def is_blocked(conn, a, b):
    """True when either student has blocked the other."""
    return bool(conn.execute("SELECT 1 FROM user_blocks WHERE (blocker_id=? AND blocked_id=?) OR (blocker_id=? AND blocked_id=?)", (a, b, b, a)).fetchone())


def has_blocked(conn, blocker, blocked):
    return bool(conn.execute("SELECT 1 FROM user_blocks WHERE blocker_id=? AND blocked_id=?", (blocker, blocked)).fetchone())


def pair_key(a, b):
    return "direct:" + ":".join(sorted((a, b)))


def can_message(conn, viewer_id, row):
    """May `viewer_id` write to the student in `row`? Friends, and someone who wrote to you, always can."""
    from .social import are_friends
    if viewer_id == row["id"] or is_blocked(conn, viewer_id, row["id"]):
        return False
    if row["message_access"] == "students" or are_friends(conn, viewer_id, row["id"]):
        return True
    return bool(conn.execute("SELECT 1 FROM messages m JOIN conversations c ON c.id=m.conversation_id WHERE c.pair_key=? AND m.author_id=?", (pair_key(viewer_id, row["id"]), row["id"])).fetchone())


def has_written_to(conn, author_id, reader_id):
    """True when `author_id` has sent `reader_id` a direct message."""
    return bool(conn.execute("SELECT 1 FROM messages m JOIN conversations c ON c.id=m.conversation_id WHERE c.pair_key=? AND m.author_id=?", (pair_key(author_id, reader_id), author_id)).fetchone())


def notify(conn, user_ids, kind, *, actor_id=None, club_id=None, post_id=None, comment_id=None, event_id=None):
    """Add one notification per user, never to the actor or across a block."""
    users = set(user_ids) - {actor_id}
    if actor_id and users:
        users -= {r[0] for r in conn.execute("SELECT blocked_id FROM user_blocks WHERE blocker_id=? UNION SELECT blocker_id FROM user_blocks WHERE blocked_id=?", (actor_id, actor_id))}
    users, stamp = sorted(users), now_iso()
    for start in range(0, len(users), 80):
        chunk = users[start:start + 80]
        rows = [value for u in chunk for value in (str(uuid.uuid4()), u, kind, actor_id, club_id, post_id, comment_id, event_id, stamp)]
        conn.execute("INSERT INTO notifications(id,user_id,kind,actor_id,club_id,post_id,comment_id,event_id,created_at) VALUES " + ",".join(["(?,?,?,?,?,?,?,?,?)"] * len(chunk)), rows)
    if users:
        # Sent to phones once the request succeeds, minus anyone who muted it.
        push.queue(users, push.notification_payload(conn, kind, actor_id=actor_id, club_id=club_id, post_id=post_id, event_id=event_id),
                   push.notification_mutes(kind, club_id=club_id, post_id=post_id))


def followers(conn, club_id):
    return [r[0] for r in conn.execute("SELECT user_id FROM follows WHERE club_id=?", (club_id,))]


def manages(conn, user_id, club_id):
    return bool(conn.execute("SELECT 1 FROM officers WHERE user_id=? AND club_id=?", (user_id, club_id)).fetchone())


def notify_post(conn, post_id, club_id, author_id):
    """A club manager's post in their own club is an announcement to its followers."""
    if manages(conn, author_id, club_id):
        notify(conn, followers(conn, club_id), "announcement", actor_id=author_id, club_id=club_id, post_id=post_id)


def notify_comment(conn, post_id, comment_id, author_id):
    post = conn.execute("SELECT author_id,club_id FROM forum_posts WHERE id=?", (post_id,)).fetchone()
    others = {r[0] for r in conn.execute("SELECT DISTINCT author_id FROM forum_comments WHERE post_id=?", (post_id,))} - {post["author_id"]}
    refs = {"actor_id": author_id, "club_id": post["club_id"], "post_id": post_id, "comment_id": comment_id}
    notify(conn, [post["author_id"]], "comment", **refs)
    notify(conn, others, "reply", **refs)


def notify_event(conn, event, kind, actor_id):
    if kind == "event_new":
        users = followers(conn, event["club_id"])
    else:
        users = [r[0] for r in conn.execute("SELECT user_id FROM saves WHERE event_id=? UNION SELECT user_id FROM rsvps WHERE event_id=?", (event["id"], event["id"]))]
    notify(conn, users, kind, actor_id=actor_id, club_id=event["club_id"], event_id=event["id"])


def unread_counts(conn, user_id):
    messages = conn.execute(f"""SELECT COUNT(*) FROM conversations c JOIN messages m ON m.conversation_id=c.id
        LEFT JOIN conversation_reads r ON r.conversation_id=c.id AND r.user_id=?
        WHERE {MINE} AND {INCOMING} AND (r.read_at IS NULL OR m.created_at>r.read_at)""", (user_id,) * (MINE_ARGS + 4)).fetchone()[0]
    notes = conn.execute("SELECT COUNT(*) FROM notifications WHERE user_id=? AND read_at IS NULL", (user_id,)).fetchone()[0]
    return {"messages": messages, "notifications": notes}


def message_recipients(conn, conversation, author_id, as_club):
    """Who a new message is for: everyone else in the conversation, minus blocks either way."""
    if conversation["kind"] == "direct":
        users = [conversation["other_id"] if conversation["starter_id"] == author_id else conversation["starter_id"]]
    elif conversation["kind"] == "group":
        users = [r[0] for r in conn.execute("SELECT user_id FROM conversation_members WHERE conversation_id=?", (conversation["id"],))]
    elif as_club:
        users = [conversation["starter_id"]]
    else:
        users = [r[0] for r in conn.execute("SELECT user_id FROM officers WHERE club_id=?", (conversation["club_id"],))]
    return sorted({u for u in users if u and u != author_id and not is_blocked(conn, author_id, u)})


def participant(conn, conversation_id, user_id):
    """The conversation, or 404 for anyone who isn't part of it."""
    row = None if "\x00" in conversation_id else conn.execute(f"SELECT c.* FROM conversations c WHERE c.id=? AND {MINE}", (conversation_id, *(user_id,) * MINE_ARGS)).fetchone()
    if not row:
        raise HTTPException(404, "Conversation not found")
    return row


def migrate(conn, kind, columns):
    """Bring a database made before group chats up to date."""
    if "name" not in columns(conn, "conversations"):
        conn.execute("ALTER TABLE conversations ADD COLUMN name TEXT")
    if kind == "postgres":
        check = conn.execute("SELECT pg_get_constraintdef(oid) FROM pg_constraint WHERE conrelid='conversations'::regclass AND conname='conversations_kind_check'").fetchone()
        if check and "group" not in check[0]:
            conn.execute("ALTER TABLE conversations DROP CONSTRAINT conversations_kind_check")
            conn.execute("ALTER TABLE conversations ADD CONSTRAINT conversations_kind_check CHECK (kind IN ('direct','club','group'))")
        return
    sql = conn.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='conversations'").fetchone()[0]
    if "'group'" in sql:
        return
    # SQLite can't change a CHECK constraint, so the table is rebuilt with the same rows. Foreign keys
    # are paused so dropping the old table doesn't delete messages with it.
    conn.execute("PRAGMA foreign_keys=OFF")
    conn.execute(sql.replace("CREATE TABLE conversations", "CREATE TABLE conversations_new", 1).replace("CHECK(kind IN ('direct','club'))", "CHECK(kind IN ('direct','club','group'))"))
    conn.execute("INSERT INTO conversations_new SELECT * FROM conversations")
    conn.execute("DROP TABLE conversations")
    conn.execute("ALTER TABLE conversations_new RENAME TO conversations")
    for statement in ("CREATE INDEX IF NOT EXISTS conversations_starter_idx ON conversations(starter_id,last_message_at)", "CREATE INDEX IF NOT EXISTS conversations_other_idx ON conversations(other_id,last_message_at)", "CREATE INDEX IF NOT EXISTS conversations_club_idx ON conversations(club_id,last_message_at)"):
        conn.execute(statement)
    conn.execute("PRAGMA foreign_keys=ON")


def register(app, store, current_user, optional_user, student_card):
    from .social import find_user
    def mark_read(conn, conversation_id, user_id, stamp):
        conn.execute("INSERT INTO conversation_reads(conversation_id,user_id,read_at) VALUES (?,?,?) ON CONFLICT(conversation_id,user_id) DO UPDATE SET read_at=excluded.read_at WHERE conversation_reads.read_at<excluded.read_at", (conversation_id, user_id, stamp))

    def insert_message(conn, conversation, user_id, as_club, body):
        # Strictly after the previous message, so order and unread counts never depend on clock ticks.
        previous = datetime.fromisoformat(conversation["last_message_at"])
        stamp = max(datetime.now(timezone.utc), previous + timedelta(microseconds=1)).isoformat(timespec="microseconds")
        conn.execute("INSERT INTO messages(id,conversation_id,author_id,as_club,body,created_at) VALUES (?,?,?,?,?,?)", (str(uuid.uuid4()), conversation["id"], user_id, int(as_club), body, stamp))
        conn.execute("UPDATE conversations SET last_message_at=? WHERE id=?", (stamp, conversation["id"]))
        mark_read(conn, conversation["id"], user_id, stamp)
        push.queue(message_recipients(conn, conversation, user_id, as_club), push.message_payload(conn, conversation, user_id, as_club, body), push.message_mutes(conversation))

    def members_of(conn, conversation_id):
        return conn.execute("SELECT u.* FROM conversation_members m JOIN users u ON u.id=m.user_id WHERE m.conversation_id=? ORDER BY m.joined_at,u.display_name", (conversation_id,)).fetchall()

    def addable(conn, user, refs, existing=()):
        """Resolve NetIDs or ids to people the caller may add to a group: friends, and people who have
        messaged them directly. Otherwise a group would get around the one-message limit for strangers."""
        from .social import are_friends
        rows, seen = [], set(existing) | {user["id"]}
        for ref in refs:
            row = find_user(conn, ref)
            if not row:
                raise HTTPException(404, f"No student has the NetID {ref.strip()[:30]}")
            if row["id"] in seen:
                continue
            if not can_message(conn, user["id"], row):
                raise HTTPException(403, f"You can't add {row['display_name']} to a group")
            if not (are_friends(conn, user["id"], row["id"]) or has_written_to(conn, row["id"], user["id"])):
                raise HTTPException(403, f"You can add {row['display_name']} once you're friends or they've messaged you")
            seen.add(row["id"])
            rows.append(row)
        return rows

    def join(conn, conversation, rows, added_by):
        for row in rows:
            conn.execute("INSERT INTO conversation_members(conversation_id,user_id,added_by,joined_at) VALUES (?,?,?,?) ON CONFLICT DO NOTHING", (conversation["id"], row["id"], added_by, now_iso()))
            # Earlier messages aren't counted as unread for someone who just joined.
            mark_read(conn, conversation["id"], row["id"], conversation["last_message_at"])

    def open_conversation(conn, key, kind, user_id, other_id=None, club_id=None):
        row = conn.execute("SELECT * FROM conversations WHERE pair_key=?", (key,)).fetchone()
        if row:
            return row
        if kind == "direct":
            since = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat(timespec="microseconds")
            if conn.execute("SELECT COUNT(*) FROM conversations WHERE kind='direct' AND starter_id=? AND created_at>?", (user_id, since)).fetchone()[0] >= NEW_DIRECT_PER_DAY:
                raise HTTPException(429, "You've started a lot of conversations today. Try again tomorrow.")
        conversation_id, stamp = str(uuid.uuid4()), now_iso()
        conn.execute("INSERT INTO conversations(id,kind,club_id,starter_id,other_id,pair_key,created_at,last_message_at) VALUES (?,?,?,?,?,?,?,?)", (conversation_id, kind, club_id, user_id, other_id, key, stamp, stamp))
        return conn.execute("SELECT * FROM conversations WHERE id=?", (conversation_id,)).fetchone()

    def send_direct(conn, user, target_id, body):
        target = find_user(conn, target_id)
        if not target:
            raise HTTPException(404, "Student not found")
        if target["id"] == user["id"]:
            raise HTTPException(422, "You can't message yourself")
        # The lock makes the first-message limit hold when two requests arrive together.
        conn.lock(pair_key(user["id"], target["id"]))
        if not can_message(conn, user["id"], target):
            raise HTTPException(403, "You can't message this student")
        conversation = open_conversation(conn, pair_key(user["id"], target["id"]), "direct", user["id"], other_id=target["id"])
        authors = {r[0] for r in conn.execute("SELECT DISTINCT author_id FROM messages WHERE conversation_id=?", (conversation["id"],))}
        if user["id"] in authors and target["id"] not in authors:
            raise HTTPException(409, "You can send another message after they reply")
        insert_message(conn, conversation, user["id"], False, body)
        return conversation["id"]

    def send_to_club(conn, user, club_id, body):
        if "\x00" in club_id or not conn.execute("SELECT 1 FROM clubs WHERE id=?", (club_id,)).fetchone():
            raise HTTPException(404, "Club not found")
        key = f"club:{club_id}:{user['id']}"
        conn.lock(key)
        if not conn.execute("SELECT 1 FROM officers WHERE club_id=?", (club_id,)).fetchone():
            raise HTTPException(409, "No one manages this club on KnightLyfe yet, so there's nobody to answer")
        existing = conn.execute("SELECT * FROM conversations WHERE pair_key=?", (key,)).fetchone()
        if not existing and manages(conn, user["id"], club_id):
            raise HTTPException(422, "You manage this club")
        conversation = existing or open_conversation(conn, key, "club", user["id"], club_id=club_id)
        answered = conn.execute("SELECT MAX(created_at) FROM messages WHERE conversation_id=? AND as_club=1", (conversation["id"],)).fetchone()[0] or ""
        waiting = conn.execute("SELECT COUNT(*) FROM messages WHERE conversation_id=? AND as_club=0 AND created_at>?", (conversation["id"], answered)).fetchone()[0]
        if waiting >= CLUB_UNANSWERED_MAX:
            raise HTTPException(409, "You've sent several questions already. You can write again after the club replies.")
        insert_message(conn, conversation, user["id"], False, body)
        return conversation["id"]

    def side(row, user_id):
        return "club" if row["kind"] == "club" and row["starter_id"] != user_id else "student"

    def conversation_list(conn, user, only=None):
        me = user["id"]
        rows = conn.execute(f"""SELECT c.*,cl.payload AS club_payload FROM conversations c LEFT JOIN clubs cl ON cl.id=c.club_id
            WHERE {MINE} {'AND c.id=?' if only else ''} ORDER BY c.last_message_at DESC LIMIT 100""", (*(me,) * MINE_ARGS, *([only] if only else []))).fetchall()
        if not rows:
            return []
        ids = [r["id"] for r in rows]
        marks = ",".join("?" * len(ids))
        unread = {r[0]: r[1] for r in conn.execute(f"""SELECT c.id,COUNT(*) FROM conversations c JOIN messages m ON m.conversation_id=c.id
            LEFT JOIN conversation_reads r ON r.conversation_id=c.id AND r.user_id=?
            WHERE c.id IN ({marks}) AND {INCOMING} AND (r.read_at IS NULL OR m.created_at>r.read_at) GROUP BY c.id""", (me, *ids, me, me, me))}
        last = {r["conversation_id"]: r for r in conn.execute(f"SELECT m.conversation_id,m.body,m.author_id,m.as_club FROM messages m WHERE m.conversation_id IN ({marks}) AND m.created_at=(SELECT MAX(x.created_at) FROM messages x WHERE x.conversation_id=m.conversation_id)", ids)}
        authors = {(r[0], r[1]) for r in conn.execute(f"SELECT DISTINCT conversation_id,author_id FROM messages WHERE conversation_id IN ({marks})", ids)}
        wanted = sorted({r["other_id"] if r["starter_id"] == me else r["starter_id"] for r in rows if r["kind"] == "direct" or (r["kind"] == "club" and r["starter_id"] != me)})
        groups = {}
        group_ids = [r["id"] for r in rows if r["kind"] == "group"]
        if group_ids:
            for member in conn.execute(f"SELECT m.conversation_id,u.* FROM conversation_members m JOIN users u ON u.id=m.user_id WHERE m.conversation_id IN ({','.join('?' * len(group_ids))}) ORDER BY m.joined_at,u.display_name", group_ids):
                groups.setdefault(member["conversation_id"], []).append(member)
        people = {p["id"]: p for p in conn.execute(f"SELECT * FROM users WHERE id IN ({','.join('?' * len(wanted))})", wanted)} if wanted else {}
        out = []
        for row in rows:
            mine, direct = side(row, me), row["kind"] == "direct"
            other_id = row["other_id"] if row["starter_id"] == me else row["starter_id"]
            card = student_card(people[other_id], user, conn) if other_id in people and row["kind"] != "group" else None
            members = [student_card(m, user, conn) for m in groups.get(row["id"], [])]
            others = [m["display_name"].split(" ")[0] for m in members if m["id"] != me]
            club = json.loads(row["club_payload"]) if row["club_payload"] else None
            tail = last.get(row["id"])  # None when every message's author has deleted their account
            i_wrote, they_wrote = (row["id"], me) in authors, (row["id"], other_id) in authors
            out.append({
                "id": row["id"], "kind": row["kind"], "side": mine,
                "title": (row["name"] or (", ".join(others[:3]) + (f" and {len(others) - 3} more" if len(others) > 3 else "") if others else "Just you")) if row["kind"] == "group" else card["display_name"] if card else club["name"] if club else "Conversation",
                "name": row["name"], "members": members if row["kind"] == "group" else None,
                "person": card,
                "club": {key: club.get(key) for key in ("id", "name", "category", "color", "logo_url")} if club else None,
                "last_message": tail["body"][:140] if tail else "", "last_is_mine": bool(tail and tail["author_id"] == me),
                "last_message_at": row["last_message_at"], "unread": unread.get(row["id"], 0),
                "needs_reply": bool(mine == "club" and tail and not tail["as_club"]),
                # A first message from a student you haven't answered yet, or one of yours they haven't.
                "request": direct and they_wrote and not i_wrote,
                "awaiting_reply": direct and i_wrote and not they_wrote,
            })
        return out

    def detail(conn, conversation_id, user):
        row = participant(conn, conversation_id, user["id"])
        summary = {**conversation_list(conn, user, only=row["id"])[0], "blocked_by_me": False}
        messages = conn.execute("SELECT m.*,u.display_name FROM messages m JOIN users u ON u.id=m.author_id WHERE m.conversation_id=? ORDER BY m.created_at DESC LIMIT ?", (row["id"], THREAD_LIMIT)).fetchall()
        can_reply, note = True, ""
        if row["kind"] == "direct":
            other_id = row["other_id"] if row["starter_id"] == user["id"] else row["starter_id"]
            other = conn.execute("SELECT * FROM users WHERE id=?", (other_id,)).fetchone()
            summary["blocked_by_me"] = has_blocked(conn, user["id"], other_id)
            if not can_message(conn, user["id"], other):
                can_reply, note = False, "You blocked this student." if summary["blocked_by_me"] else "You can't message this student."
            elif summary["awaiting_reply"]:
                can_reply, note = False, "You can send another message after they reply."
        elif row["kind"] == "group":
            pass  # every member can write
        elif summary["side"] == "student" and not conn.execute("SELECT 1 FROM officers WHERE club_id=?", (row["club_id"],)).fetchone():
            can_reply, note = False, "No one manages this club on KnightLyfe right now."
        return {**summary, "can_reply": can_reply, "reply_note": note, "messages": [
            {"id": m["id"], "body": m["body"], "created_at": m["created_at"], "mine": m["author_id"] == user["id"], "as_club": bool(m["as_club"]), "author_id": m["author_id"], "author_name": m["display_name"]} for m in reversed(messages)]}

    @app.get("/api/inbox/unread")
    def inbox_unread(user=Depends(current_user)):
        with store.connect() as conn:
            return unread_counts(conn, user["id"])

    @app.get("/api/inbox")
    def inbox(user=Depends(current_user)):
        with store.connect() as conn:
            rows = conn.execute("""SELECT n.*,u.display_name AS actor_name,p.title AS post_title,fc.body AS comment_body,e.payload AS event_payload,c.payload AS club_payload
                FROM notifications n LEFT JOIN users u ON u.id=n.actor_id LEFT JOIN forum_posts p ON p.id=n.post_id
                LEFT JOIN forum_comments fc ON fc.id=n.comment_id LEFT JOIN events e ON e.id=n.event_id LEFT JOIN clubs c ON c.id=n.club_id
                WHERE n.user_id=? ORDER BY n.created_at DESC,n.id DESC LIMIT ?""", (user["id"], NOTIFICATION_LIMIT)).fetchall()
            return {"conversations": conversation_list(conn, user), "unread": unread_counts(conn, user["id"]), "notifications": [{
                "id": n["id"], "kind": n["kind"], "created_at": n["created_at"], "read": n["read_at"] is not None,
                # Event notices come from the club, not from a named manager.
                "actor_id": None if n["event_id"] else n["actor_id"], "actor_name": None if n["event_id"] else n["actor_name"],
                "club_id": n["club_id"], "club_name": json.loads(n["club_payload"])["name"] if n["club_payload"] else "",
                "post_id": n["post_id"], "event_id": n["event_id"],
                "title": n["post_title"] or (json.loads(n["event_payload"])["title"] if n["event_payload"] else ""),
                "excerpt": (n["comment_body"] or "")[:160]} for n in rows]}

    @app.post("/api/notifications/read")
    def read_notifications(body: ReadNotifications, user=Depends(current_user)):
        with store.connect() as conn:
            conn.execute("UPDATE notifications SET read_at=? WHERE user_id=? AND read_at IS NULL" + (" AND id=?" if body.id else ""), (now_iso(), user["id"], *([body.id.replace("\x00", "")] if body.id else [])))
            return unread_counts(conn, user["id"])

    @app.post("/api/conversations/direct", status_code=201)
    def start_direct(body: DirectInput, user=Depends(current_user)):
        with store.connect() as conn:
            return detail(conn, send_direct(conn, user, body.user_id, body.body), user)

    @app.post("/api/conversations/club", status_code=201)
    def ask_club(body: ClubQuestion, user=Depends(current_user)):
        with store.connect() as conn:
            return detail(conn, send_to_club(conn, user, body.club_id, body.body), user)

    @app.post("/api/conversations/group", status_code=201)
    def start_group(body: GroupInput, user=Depends(current_user)):
        with store.connect() as conn:
            rows = addable(conn, user, body.members)
            if len(rows) < 2:
                raise HTTPException(422, "A group needs at least two other people. Message one person directly instead.")
            since = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat(timespec="microseconds")
            if conn.execute("SELECT COUNT(*) FROM conversations WHERE kind='group' AND starter_id=? AND created_at>?", (user["id"], since)).fetchone()[0] >= NEW_GROUPS_PER_DAY:
                raise HTTPException(429, "You've started a lot of groups today. Try again tomorrow.")
            conversation_id, stamp = str(uuid.uuid4()), now_iso()
            conn.execute("INSERT INTO conversations(id,kind,starter_id,pair_key,name,created_at,last_message_at) VALUES (?,?,?,?,?,?,?)", (conversation_id, "group", user["id"], "group:" + conversation_id, body.name or None, stamp, stamp))
            conversation = conn.execute("SELECT * FROM conversations WHERE id=?", (conversation_id,)).fetchone()
            join(conn, conversation, [conn.execute("SELECT * FROM users WHERE id=?", (user["id"],)).fetchone(), *rows], user["id"])
            if body.body:
                insert_message(conn, conversation, user["id"], False, body.body)
            return detail(conn, conversation_id, user)

    def group_of(conn, conversation_id, user):
        row = participant(conn, conversation_id, user["id"])
        if row["kind"] != "group":
            raise HTTPException(404, "Conversation not found")
        return row

    @app.post("/api/conversations/{conversation_id}/members")
    def add_members(conversation_id: str, body: AddMembers, user=Depends(current_user)):
        with store.connect() as conn:
            conn.lock("group:" + conversation_id)
            row = group_of(conn, conversation_id, user)
            current = [m["id"] for m in members_of(conn, row["id"])]
            rows = addable(conn, user, body.members, current)
            if len(current) + len(rows) > GROUP_MAX:
                raise HTTPException(409, f"Groups can have at most {GROUP_MAX} people")
            join(conn, row, rows, user["id"])
            return detail(conn, conversation_id, user)

    @app.put("/api/conversations/{conversation_id}/name")
    def rename_group(conversation_id: str, body: GroupName, user=Depends(current_user)):
        with store.connect() as conn:
            group_of(conn, conversation_id, user)
            conn.execute("UPDATE conversations SET name=? WHERE id=?", (body.name or None, conversation_id))
            return detail(conn, conversation_id, user)

    @app.post("/api/conversations/{conversation_id}/leave")
    def leave_group(conversation_id: str, user=Depends(current_user)):
        """Leave a group. Your earlier messages stay; the group ends when its last member leaves."""
        with store.connect() as conn:
            conn.lock("group:" + conversation_id)
            group_of(conn, conversation_id, user)
            conn.execute("DELETE FROM conversation_members WHERE conversation_id=? AND user_id=?", (conversation_id, user["id"]))
            conn.execute("DELETE FROM conversation_reads WHERE conversation_id=? AND user_id=?", (conversation_id, user["id"]))
            if not conn.execute("SELECT 1 FROM conversation_members WHERE conversation_id=?", (conversation_id,)).fetchone():
                conn.execute("DELETE FROM conversations WHERE id=?", (conversation_id,))
            return unread_counts(conn, user["id"])

    @app.get("/api/conversations/{conversation_id}")
    def conversation(conversation_id: str, user=Depends(current_user)):
        with store.connect() as conn:
            return detail(conn, conversation_id, user)

    @app.post("/api/conversations/{conversation_id}/messages", status_code=201)
    def reply(conversation_id: str, body: MessageInput, user=Depends(current_user)):
        with store.connect() as conn:
            row = participant(conn, conversation_id, user["id"])
            if row["kind"] == "group":
                conn.lock(row["pair_key"])
                insert_message(conn, participant(conn, conversation_id, user["id"]), user["id"], False, body.body)
            elif row["kind"] == "direct":
                send_direct(conn, user, row["other_id"] if row["starter_id"] == user["id"] else row["starter_id"], body.body)
            elif side(row, user["id"]) == "student":
                send_to_club(conn, user, row["club_id"], body.body)
            else:
                conn.lock(row["pair_key"])
                # Read again under the lock: someone may have written, or this manager been removed.
                insert_message(conn, participant(conn, conversation_id, user["id"]), user["id"], True, body.body)
            return detail(conn, conversation_id, user)

    @app.post("/api/conversations/{conversation_id}/read")
    def read_conversation(conversation_id: str, user=Depends(current_user)):
        with store.connect() as conn:
            mark_read(conn, conversation_id, user["id"], participant(conn, conversation_id, user["id"])["last_message_at"])
            return unread_counts(conn, user["id"])

    @app.put("/api/users/{user_id}/block")
    def block(user_id: str, user=Depends(current_user)):
        with store.connect() as conn:
            target = find_user(conn, user_id)
            if not target:
                raise HTTPException(404, "Student not found")
            user_id = target["id"]
            if user_id == user["id"]:
                raise HTTPException(422, "You can't block yourself")
            conn.execute("INSERT INTO user_blocks VALUES (?,?,?) ON CONFLICT DO NOTHING", (user["id"], user_id, now_iso()))
            # Blocking also ends a friendship or request between the two.
            conn.execute("DELETE FROM friendships WHERE (requester_id=? AND addressee_id=?) OR (requester_id=? AND addressee_id=?)", (user["id"], user_id, user_id, user["id"]))
        return {"blocked": True}

    @app.delete("/api/users/{user_id}/block")
    def unblock(user_id: str, user=Depends(current_user)):
        with store.connect() as conn:
            conn.execute("DELETE FROM user_blocks WHERE blocker_id=? AND blocked_id=?", (user["id"], user_id.replace("\x00", "")))
        return {"blocked": False}

    @app.get("/api/clubs/{club_id}/managers")
    def club_managers(club_id: str, request: Request):
        """Who manages a club. Names are for signed-in students; guests get only the count."""
        club_id = club_id.replace("\x00", "")
        store.record("clubs", club_id)
        viewer = optional_user(request)
        with store.connect() as conn:
            rows = conn.execute("SELECT u.* FROM users u JOIN officers o ON o.user_id=u.id WHERE o.club_id=? ORDER BY u.display_name,u.id", (club_id,)).fetchall()
            existing = conn.execute("SELECT id FROM conversations WHERE pair_key=?", (f"club:{club_id}:{viewer['id']}",)).fetchone() if viewer else None
            return {"count": len(rows), "managers": [student_card(r, viewer, conn) for r in rows] if viewer else [], "is_manager": bool(viewer and any(r["id"] == viewer["id"] for r in rows)), "conversation_id": existing[0] if existing else None}
