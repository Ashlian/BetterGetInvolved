"""NetIDs and friends.

Every account has a NetID: the part of its ScarletMail address before the @. It is each profile's
public identifier (profile links are /u/<netid>, and messages can be addressed by it), so it is
shown to other signed-in students. It never changes, unlike the display name.

Friends are mutual: one student asks, the other accepts. Friends can see each other's profile even
when it is private, the clubs each other follows, and can always message each other.
"""

import re
import uuid
from datetime import datetime, timedelta, timezone

from fastapi import Depends, HTTPException

FRIEND_SCHEMA = """
CREATE TABLE IF NOT EXISTS friendships(requester_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE, addressee_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE, status TEXT NOT NULL CHECK(status IN ('pending','accepted')), created_at TEXT NOT NULL, accepted_at TEXT, PRIMARY KEY(requester_id,addressee_id));
CREATE INDEX IF NOT EXISTS friendships_addressee_idx ON friendships(addressee_id,status);
"""

NETID_PATTERN = re.compile(r"^[a-z0-9]{1,30}$")
REQUESTS_PER_DAY = 50
FEED_LIMIT = 40


def now_iso():
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def netid_from_email(email):
    """The NetID part of an address: letters and digits before the @, lowercased."""
    return re.sub(r"[^a-z0-9]", "", email.split("@", 1)[0].lower())[:30] or "student"


def assign_netid(conn, user_id, email):
    """Give an account its NetID. ScarletMail addresses are unique, so their NetIDs are too; any
    other address (local demo or password accounts) gets a number added if its name is taken."""
    base, candidate, n = netid_from_email(email), None, 1
    candidate = base
    while conn.execute("SELECT 1 FROM users WHERE netid=? AND id<>?", (candidate, user_id)).fetchone():
        n += 1
        candidate = f"{base[:27]}{n}"
    conn.execute("UPDATE users SET netid=? WHERE id=?", (candidate, user_id))
    return candidate


def backfill_netids(conn):
    for row in conn.execute("SELECT id,email FROM users WHERE netid IS NULL ORDER BY created_at,id").fetchall():
        assign_netid(conn, row[0], row[1])


def find_user(conn, ref):
    """A user by account id (from a post or list) or by NetID (typed, or from a /u/ link)."""
    ref = (ref or "").strip().replace("\x00", "")[:100]
    if not ref:
        return None
    if "-" in ref:
        return conn.execute("SELECT * FROM users WHERE id=?", (ref,)).fetchone()
    return conn.execute("SELECT * FROM users WHERE netid=?", (ref.lower().lstrip("@"),)).fetchone()


def relation(conn, me, other):
    """'friends', 'outgoing' (I asked), 'incoming' (they asked), or 'none'."""
    row = conn.execute("SELECT requester_id,status FROM friendships WHERE (requester_id=? AND addressee_id=?) OR (requester_id=? AND addressee_id=?)", (me, other, other, me)).fetchone()
    if not row:
        return "none"
    if row["status"] == "accepted":
        return "friends"
    return "outgoing" if row["requester_id"] == me else "incoming"


def are_friends(conn, a, b):
    return a != b and relation(conn, a, b) == "friends"


FRIEND_IDS = "SELECT CASE WHEN requester_id=? THEN addressee_id ELSE requester_id END FROM friendships WHERE status='accepted' AND (requester_id=? OR addressee_id=?)"


def friend_ids(conn, user_id):
    return [r[0] for r in conn.execute(FRIEND_IDS, (user_id, user_id, user_id))]


def register(app, store, current_user, student_card, public_club, notify, is_blocked):
    def card(conn, row, viewer):
        return student_card(row, viewer, conn)

    @app.get("/api/friends")
    def friends(user=Depends(current_user)):
        me = user["id"]
        with store.connect() as conn:
            rows = conn.execute("""SELECT u.*,f.requester_id,f.status,f.created_at AS asked_at,f.accepted_at FROM friendships f
                JOIN users u ON u.id=CASE WHEN f.requester_id=? THEN f.addressee_id ELSE f.requester_id END
                WHERE f.requester_id=? OR f.addressee_id=? ORDER BY u.display_name,u.id""", (me, me, me)).fetchall()
            out = {"friends": [], "incoming": [], "outgoing": []}
            for row in rows:
                group = "friends" if row["status"] == "accepted" else "outgoing" if row["requester_id"] == me else "incoming"
                out[group].append({**card(conn, row, user), "since": row["accepted_at"] or row["asked_at"]})
        return out

    @app.put("/api/friends/{ref}")
    def befriend(ref: str, user=Depends(current_user)):
        """Ask someone to be friends, or accept their request."""
        me = user["id"]
        with store.connect() as conn:
            other = find_user(conn, ref)
            if not other:
                raise HTTPException(404, "No student has that NetID")
            if other["id"] == me:
                raise HTTPException(422, "You can't add yourself")
            conn.lock("friends:" + ":".join(sorted((me, other["id"]))))
            if is_blocked(conn, me, other["id"]):
                raise HTTPException(403, "You can't add this student")
            state = relation(conn, me, other["id"])
            if state == "incoming":
                conn.execute("UPDATE friendships SET status='accepted',accepted_at=? WHERE requester_id=? AND addressee_id=?", (now_iso(), other["id"], me))
                notify(conn, [other["id"]], "friend_accepted", actor_id=me)
                state = "friends"
            elif state == "none":
                since = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat(timespec="microseconds")
                if conn.execute("SELECT COUNT(*) FROM friendships WHERE requester_id=? AND created_at>?", (me, since)).fetchone()[0] >= REQUESTS_PER_DAY:
                    raise HTTPException(429, "You've sent a lot of friend requests today. Try again tomorrow.")
                conn.execute("INSERT INTO friendships(requester_id,addressee_id,status,created_at) VALUES (?,?,?,?)", (me, other["id"], "pending", now_iso()))
                notify(conn, [other["id"]], "friend_request", actor_id=me)
                state = "outgoing"
        return {"relation": state}

    @app.delete("/api/friends/{ref}")
    def unfriend(ref: str, user=Depends(current_user)):
        """Cancel a request, decline one, or end a friendship. Nobody is told."""
        with store.connect() as conn:
            other = find_user(conn, ref)
            if other:
                me = user["id"]
                conn.execute("DELETE FROM friendships WHERE (requester_id=? AND addressee_id=?) OR (requester_id=? AND addressee_id=?)", (me, other["id"], other["id"], me))
                conn.execute("DELETE FROM notifications WHERE kind IN ('friend_request','friend_accepted') AND ((user_id=? AND actor_id=?) OR (user_id=? AND actor_id=?))", (me, other["id"], other["id"], me))
        return {"relation": "none"}

    @app.get("/api/friends/following")
    def friends_following(user=Depends(current_user)):
        """Clubs your friends follow, most recently followed first, with which friends follow each."""
        me = user["id"]
        by_id = {club["id"]: club for club in store.records("clubs")}
        with store.connect() as conn:
            rows = conn.execute(f"SELECT f.club_id,f.created_at,u.* FROM follows f JOIN users u ON u.id=f.user_id WHERE f.user_id IN ({FRIEND_IDS})", (me, me, me)).fetchall()
            mine = {r[0] for r in conn.execute("SELECT club_id FROM follows WHERE user_id=?", (me,))}
            clubs = {}
            for row in rows:
                if row["club_id"] not in by_id:
                    continue
                entry = clubs.setdefault(row["club_id"], {"friends": [], "latest": ""})
                entry["friends"].append(card(conn, row, user))
                entry["latest"] = max(entry["latest"], row["created_at"] or "")
        ordered = sorted(clubs.items(), key=lambda item: (item[1]["latest"], len(item[1]["friends"])), reverse=True)[:FEED_LIMIT]
        return [{"club": public_club(by_id[club_id], user), "friends": entry["friends"], "latest": entry["latest"] or None, "following": club_id in mine} for club_id, entry in ordered]
