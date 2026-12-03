# Installable App and Push Notifications Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make ClRUb installable to a phone's home screen as a progressive web app (PWA), and send push notifications for new messages and every existing inbox notification. Each student can turn categories off and mute individual clubs, chats and forum threads. The installed app shows the unread count on its icon.

**Architecture:** The backend gets one new module, `backend/push.py`. It stores each device's push subscription and each student's mutes, and it builds the notification text. During a request, `notify()` and the message insert add pushes to a per-request queue, along with the mute keys that apply to each one. After the route's database transaction commits, the HTTP middleware drops recipients who muted any of those keys and sends the rest. The frontend gets a manifest, icons, a service worker, a "Notifications" card in Profile, and mute buttons on clubs, chats and forum threads. All traffic keeps going through the existing `/api` proxy and session cookie.

**Tech Stack:** FastAPI + SQLite/Postgres (`backend/db.py`), `pywebpush` (new), Next.js 16 App Router, React 19, browser Push API and Notifications API.

**Spec:** No separate spec file. The design was agreed in conversation and is written down under "Design decisions" below. Executors should treat that section as the spec.

## Design decisions (spec)

1. **What gets pushed:** every row `messaging.notify()` creates, plus every new chat message. Nothing else.
2. **Notification text:**
   - **Inbox notifications:** the title is always `ClRUb`. The body matches the inbox wording in `components/inbox.tsx` (`NOTICE`, lines 182–192).
   - **Messages:** these show a preview of the text. Whitespace is collapsed to single spaces, and the preview is cut to 100 characters followed by `…`.
   - **Limits:** every title and body is at most 120 characters.
3. **Where a tap goes:** `comment`/`reply`/`announcement` → `/forums/{post_id}`. `event_new`/`event_changed`/`event_cancelled`/`event_back` → `/events/{event_id}`. `friend_request`/`friend_accepted` → `/u/{actor netid}`. `manager_added` → `/clubs/{club_id}`. Messages and anything unknown → `/inbox`.
4. **Opting in:** notifications are off on a device until the student taps "Turn on" in Profile. The site never asks for permission on page load.
5. **Categories.** Each student can switch any of these off. They're all on by default, and the setting applies to all of that student's devices.

   | Category id | Label | Covers |
   |---|---|---|
   | `messages` | Messages | Direct messages, group chats, club questions and answers |
   | `announcements` | Club announcements | `announcement` |
   | `events` | Events | `event_new`, `event_changed`, `event_cancelled`, `event_back` |
   | `forums` | Forum replies | `comment`, `reply` |
   | `friends` | Friend requests | `friend_request`, `friend_accepted` |
   | `management` | Club management | `manager_added` |

6. **Mutes:**
   - **A club:** silences that club's `announcement` and `event_new`. It does **not** silence time changes or cancellations for events the student saved or RSVPed to. They asked for those personally.
   - **A chat:** silences new messages in that conversation.
   - **A forum thread:** silences `comment` and `reply` on that post.
7. **Muting affects phone notifications only.** The Inbox still shows everything, and unread counts don't change.
8. **One device, one account:** a subscription belongs to the account that registered it. Signing out deletes the subscriptions created under that session. Signing in as someone else and turning notifications on moves that device's subscription to the new account.
9. **Server-side safety:**
   - Only push-service endpoints on the allowlist are accepted. The server makes POST requests to these URLs, so an open list would let anyone point the server at arbitrary addresses.
   - Each account keeps at most 10 subscriptions, and the oldest is dropped first.
   - A 404 or 410 from a push service deletes that subscription.
   - Any other failure is logged and ignored. It never fails the student's request.
   - Students can only mute chats they're part of.
10. **Keys:** VAPID keys live only in the API project's environment. The browser gets the public key from `GET /api/push/config`. If the keys aren't set, the endpoint returns `public_key: null`, the UI hides all notification controls, and nothing is sent.
11. **iPhone:** push works only after the app is installed to the home screen (iOS 16.4+). In Safari, the card shows install steps instead of the button.

## Global Constraints

- Every SQL statement must run on both SQLite and Postgres: `?` placeholders, with `ON CONFLICT ... DO UPDATE/NOTHING` for upserts (see `backend/db.py` docstring).
- The deployed API is Python `>=3.12,<3.13` (`backend/pyproject.toml`). Every new dependency is pinned with `==` in **both** `backend/requirements.txt` and `backend/pyproject.toml`, and `test_deploy_dependencies_match_local_requirements` must keep passing.
- Read the matching guide in `node_modules/next/dist/docs/` before writing any frontend code. AGENTS.md requires this, because this Next.js version differs from older ones. Read these at minimum: `01-app/02-guides/progressive-web-apps.md`, `01-app/03-api-reference/03-file-conventions/01-metadata/manifest.md`, `.../01-metadata/app-icons.md`.
- No new JavaScript dependencies. Icons come from `lucide-react`, which is already installed.
- New user-owned routes use `Depends(current_user)`. They never take a user id from the client.
- Run the full checks at the end of every task: `.venv/bin/python -m pytest backend/tests -q`, plus `pnpm typecheck` for frontend tasks.
- **Local only.** Nothing in this plan is committed, pushed or deployed. Changes stay in the working tree for the user to review. VAPID keys go only in the git-ignored `.env`.

## Review Focus

1. **A shared phone:** student A signs out and B signs in on the same device. A's pushes must stop, and B must get only B's. Tested in Task 1 (`test_logout_removes_this_sessions_subscriptions`, `test_same_device_moves_to_the_new_account`).
2. **What a mute covers:** a muted club must not silence a cancellation for an event the student RSVPed to. Muting one club, chat or thread must not silence another, and nothing muted may disappear from the Inbox. Tested in Task 3 (`test_mutes_and_categories_silence_only_what_they_name`).
3. **Bad endpoint URLs:** for example `http://169.254.169.254/...`, `https://localhost/...`, `https://fcm.googleapis.com.evil.example/...`, or plain `http`. All must be rejected with 422. Tested in Task 1 (`test_only_push_service_endpoints_are_accepted`).
4. **Blocked users and the author:** neither may get a push. Message recipients exclude the author and anyone blocked either way. Tested in Task 3 (`test_message_pushes_skip_the_author_and_blocked_people`).
5. **Dead or flaky subscriptions:**
   - 404 and 410 remove the row.
   - A 500 or an exception keeps the row.
   - The student's request still succeeds in every case.

   Tested in Task 2 (`test_gone_subscriptions_are_deleted_and_errors_are_ignored`).

---

### Task 1: Subscription storage and endpoints

**Files:**
- Create: `backend/push.py`
- Modify: `backend/app.py`:
  - `SCHEMA` (line 359): append `+ push.PUSH_SCHEMA`
  - imports (line 34): add `push`
  - `create_app` signature (line 617)
  - logout route (lines 1080–1087)
  - no-store path list (line 731)
  - registration next to `messaging.register` (line 1604)
- Test: `backend/tests/test_push.py`

**Interfaces:**
- Produces:
  - `push.PUSH_SCHEMA: str`, which defines two tables and an index:
    - `push_subscriptions(endpoint TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE, session_hash TEXT, p256dh TEXT NOT NULL, auth TEXT NOT NULL, created_at TEXT NOT NULL)`
    - index `push_subscriptions_user_idx ON push_subscriptions(user_id, created_at)`
    - `push_mutes(user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE, target_kind TEXT NOT NULL CHECK(target_kind IN ('category','club','conversation','post')), target_id TEXT NOT NULL, created_at TEXT NOT NULL, PRIMARY KEY(user_id, target_kind, target_id))`. Tasks 2–4 use it. It is created now so the schema lands in one piece.
  - `push.PUSH_HOSTS = ("fcm.googleapis.com", "web.push.apple.com", "updates.push.services.mozilla.com")` and `push.PUSH_HOST_SUFFIXES = (".push.apple.com", ".notify.windows.com")`
  - `push.MAX_SUBSCRIPTIONS = 10`
  - `push.allowed_endpoint(url: str) -> bool`
  - `push.register(app, store, current_user, session_hash, public_key: str | None, participant) -> None`. `participant` is `messaging.participant`, passed in so `push.py` never imports `messaging`. Task 4 uses it.
  - In `app.py`: `session_hash(request) -> str | None`, the sha256 hex of the `bgi_session` cookie, or `None`.
  - `create_app(..., push_sender=None, vapid_public_key=None)`. `vapid_public_key` defaults to `os.getenv("VAPID_PUBLIC_KEY", "").strip() or None`. `push_sender` is used in Task 2.
- HTTP:
  - `GET /api/push/config` → `{"public_key": str | null}`. No sign-in needed.
  - `PUT /api/push/subscription` with body `{"endpoint": str, "keys": {"p256dh": str, "auth": str}}` → `{"ok": true}`. Requires sign-in.
  - `DELETE /api/push/subscription` with body `{"endpoint": str}` → `{"ok": true}`. Requires sign-in, and deletes only the caller's own row.

- [ ] **Step 1: Write the failing tests** in `backend/tests/test_push.py`.
  - **Fixture:** build it like `test_messaging.py`'s `api`, also passing `push_sender=sender, vapid_public_key="test-public-key"`. Return `(client, db, sender, app)`.
  - **`FakeSender`:** records `(endpoint, json.loads(data))` in `self.sent`. It returns `self.status.get(endpoint, 201)` and raises `RuntimeError` for endpoints in `self.raise_for: set[str]`.
  - **Signing in:** reuse `sign_in` from `test_profile`.

```python
SUB = {"endpoint": "https://fcm.googleapis.com/fcm/send/device-1", "keys": {"p256dh": "B" * 87, "auth": "A" * 22}}

def subscribe(client, sub=SUB): return client.put("/api/push/subscription", json=sub)
def rows(db):
    with SQLite(db).connect() as conn: return [dict(r) for r in conn.execute("SELECT endpoint,user_id,session_hash FROM push_subscriptions ORDER BY created_at")]

def test_config_reports_the_public_key(api):
    assert api[0].get("/api/push/config").json() == {"public_key": "test-public-key"}

def test_subscribing_requires_sign_in(api):
    assert subscribe(api[0]).status_code == 401

def test_subscribe_is_idempotent_and_unsubscribe_removes_only_your_own(api):
    client, db, *_ = api
    a = sign_in(client, 1)
    assert subscribe(client).status_code == 200 and subscribe(client).status_code == 200
    assert [r["user_id"] for r in rows(db)] == [a["id"]]
    sign_in(client, 2)
    assert client.request("DELETE", "/api/push/subscription", json={"endpoint": SUB["endpoint"]}).status_code == 200
    assert [r["user_id"] for r in rows(db)] == [a["id"]]   # B can't remove A's device

def test_only_push_service_endpoints_are_accepted(api):
    client, *_ = api
    sign_in(client, 1)
    for bad in ("http://fcm.googleapis.com/x", "https://169.254.169.254/x", "https://localhost/x",
                "https://fcm.googleapis.com.evil.example/x", "https://evilpush.apple.com/x", "https://x" + "a" * 1100):
        assert subscribe(client, {**SUB, "endpoint": bad}).status_code == 422, bad
    for good in ("https://web.push.apple.com/abc", "https://api.push.apple.com/abc",
                 "https://updates.push.services.mozilla.com/wpush/v2/abc", "https://wns2-bl2p.notify.windows.com/w/?token=abc"):
        assert subscribe(client, {**SUB, "endpoint": good}).status_code == 200, good
    assert subscribe(client, {**SUB, "keys": {"p256dh": "not base64!", "auth": "A" * 22}}).status_code == 422

def test_each_account_keeps_at_most_ten_devices(api):
    client, db, *_ = api
    sign_in(client, 1)
    for n in range(12): subscribe(client, {**SUB, "endpoint": f"https://fcm.googleapis.com/fcm/send/d{n}"})
    assert [r["endpoint"].rsplit("/", 1)[1] for r in rows(db)] == [f"d{n}" for n in range(2, 12)]

def test_logout_removes_this_sessions_subscriptions(api):
    client, db, *_ = api
    sign_in(client, 1); subscribe(client)
    client.post("/api/auth/logout")
    assert rows(db) == []

def test_same_device_moves_to_the_new_account(api):
    # A's session is still alive (e.g. it expired rather than signed out); B subscribes the same browser.
    client, db, _, app = api
    sign_in(client, 1); subscribe(client)
    with TestClient(app, headers=ORIGIN, base_url="https://testserver") as other:
        b = sign_in(other, 2); subscribe(other)
    assert [r["user_id"] for r in rows(db)] == [b["id"]]

def test_deleting_the_account_removes_its_devices(api):
    client, db, *_ = api
    sign_in(client, 1); subscribe(client)
    client.delete("/api/auth/me")
    assert rows(db) == []
```

- [ ] **Step 2: Run the tests to confirm they fail.**
Run: `.venv/bin/python -m pytest backend/tests/test_push.py -q`
Expected: FAIL. The error is `create_app() got an unexpected keyword argument 'push_sender'`.

- [ ] **Step 3: Implement it.** Build `backend/push.py` to the interfaces above, then wire it into `app.py`.
  - **`allowed_endpoint`:** the URL is at most 1024 characters, the scheme is `https`, there is no explicit port, and the hostname is exactly one of `PUSH_HOSTS` or ends with one of `PUSH_HOST_SUFFIXES`.
  - **Request model:** a Pydantic model whose `endpoint` validator calls `allowed_endpoint`. `p256dh` and `auth` must match `^[A-Za-z0-9_-]+={0,2}$` and be at most 128 characters.
  - **PUT:** upsert by `endpoint` (`ON CONFLICT(endpoint) DO UPDATE SET user_id, session_hash, p256dh, auth, created_at`). Then delete the user's rows beyond the newest `MAX_SUBSCRIPTIONS`, by `created_at`.
  - **Logout:** before deleting the session, run `DELETE FROM push_subscriptions WHERE session_hash=?`.
  - **No-store list:** add `"/api/push"` to the tuple at line 731.

- [ ] **Step 4: Run the tests to confirm they pass.**
Run: `.venv/bin/python -m pytest backend/tests -q`
Expected: everything passes. The Postgres tests are skipped, as they are today.

---

### Task 2: Per-request queue, mute filtering and delivery

**Files:**
- Modify: `backend/push.py`
- Modify: `backend/app.py`, the `security` middleware (lines 692–733)
- Test: `backend/tests/test_push.py`

**Interfaces:**
- Consumes: Task 1's tables, and `push_sender` from `create_app`.
- Produces:
  - `push.pending: ContextVar[list | None]`, with a default of `None`.
  - `push.queue(user_ids: Iterable[str], payload: dict, mutes: list[tuple[str, str]]) -> None`. It appends `(list(user_ids), payload, mutes)` when a list is set, and does nothing otherwise. That way scripts and tests that call `notify()` outside a request never send.
  - `mutes` lists `(target_kind, target_id)` keys. A recipient with a `push_mutes` row matching **any** of them is skipped.
  - `push.deliver(store, items: list[tuple[list[str], dict, list[tuple[str, str]]]], sender: Callable[[dict, str], int]) -> None`
  - A sender is called as `sender({"endpoint": ..., "keys": {"p256dh": ..., "auth": ...}}, json_string)` and returns the HTTP status code from the push service.

- [ ] **Step 1: Write the failing tests.**
  - **Test routes:** register them inside a test with `app.add_api_route(path, fn, methods=["POST"])`.
  - **Payload:** use `PAYLOAD = {"title": "ClRUb", "body": "hi", "url": "/inbox", "tag": "t"}`.
  - **Mute keys:** use `KEYS = [("category", "messages"), ("conversation", "c1")]`.
  - **Mute rows:** insert them directly with SQL. Task 4 adds the endpoints that create them.

```python
def ping_route(app, user_id, keys=KEYS):
    app.add_api_route("/api/test/ping", lambda: push.queue([user_id], PAYLOAD, keys) or {"ok": True}, methods=["POST"])

def mute(db, user_id, kind, target):
    with SQLite(db).connect() as conn:
        conn.execute("INSERT INTO push_mutes VALUES (?,?,?,?)", (user_id, kind, target, "2026-12-03T00:00:00+00:00"))

def test_queued_pushes_are_sent_after_the_request(api):
    client, db, sender, app = api
    a = sign_in(client, 1); subscribe(client); ping_route(app, a["id"])
    assert client.post("/api/test/ping").status_code == 200
    assert sender.sent == [(SUB["endpoint"], PAYLOAD)]

def test_a_matching_mute_skips_the_recipient(api):
    client, db, sender, app = api
    a = sign_in(client, 1); subscribe(client); ping_route(app, a["id"])
    mute(db, a["id"], "conversation", "c2"); client.post("/api/test/ping")
    assert len(sender.sent) == 1                      # a different chat's mute doesn't apply
    mute(db, a["id"], "conversation", "c1"); client.post("/api/test/ping")
    assert len(sender.sent) == 1                      # this chat is muted now

def test_failed_requests_send_nothing(api):
    client, db, sender, app = api
    a = sign_in(client, 1); subscribe(client)
    def fail():
        push.queue([a["id"]], PAYLOAD, KEYS); raise HTTPException(409, "nope")
    app.add_api_route("/api/test/fail", fail, methods=["POST"])
    assert client.post("/api/test/fail").status_code == 409
    assert sender.sent == []

def test_gone_subscriptions_are_deleted_and_errors_are_ignored(api):
    client, db, sender, app = api
    a = sign_in(client, 1); ping_route(app, a["id"])
    for n in (404, 410, 500, 0): subscribe(client, {**SUB, "endpoint": f"https://fcm.googleapis.com/fcm/send/s{n}"})
    sender.status = {f"https://fcm.googleapis.com/fcm/send/s{n}": n for n in (404, 410, 500)}
    sender.raise_for = {"https://fcm.googleapis.com/fcm/send/s0"}
    assert client.post("/api/test/ping").status_code == 200
    assert sorted(r["endpoint"].rsplit("/", 1)[1] for r in rows(db)) == ["s0", "s500"]

def test_no_sender_means_nothing_is_sent(tmp_path):
    # Same setup as the fixture, but create_app(..., vapid_public_key=None) with no push_sender.
    # Sign in and subscribe, then POST to a ping route that queues a push: it returns 200
    # and nothing raises. GET /api/push/config returns {"public_key": None}.
```

- [ ] **Step 2: Run the tests to confirm they fail.**
Run: `.venv/bin/python -m pytest backend/tests/test_push.py -q`
Expected: FAIL. The error is `AttributeError: module 'backend.push' has no attribute 'queue'`.

- [ ] **Step 3: Implement it.**
  - **`deliver`:**
    1. For each item, drop recipients who have a `push_mutes` row matching any of its keys. Query in chunks of 80 user ids, like `messaging.notify`.
    2. Merge the remaining items into per-user payload lists, and load those users' subscriptions.
    3. Call `sender` through a `ThreadPoolExecutor(max_workers=8)`.
    4. Afterwards, delete every endpoint that returned 404 or 410.
    5. Log exceptions with `logging.getLogger(__name__).warning` and swallow them.
  - **Middleware:** the order matters because of how context variables pass into the route's worker thread, so use this exact shape around `call_next`:

```python
token = push.pending.set([])
try:
    response = await call_next(request)
finally:
    items = push.pending.get()
    push.pending.reset(token)
if items and push_sender and response.status_code < 400:
    await asyncio.to_thread(push.deliver, store, items, push_sender)
```

  This works because the list object is shared with the threadpool context FastAPI copies for sync routes. The route's database transaction has committed by the time `call_next` returns.

- [ ] **Step 4: Run the tests to confirm they pass.**
Run: `.venv/bin/python -m pytest backend/tests -q`
Expected: everything passes.

---

### Task 3: Push for notifications and messages

**Files:**
- Modify: `backend/push.py`
- Modify: `backend/messaging.py`:
  - `notify` (line 128)
  - `insert_message` (line 208)
  - a new `message_recipients`
- Test: `backend/tests/test_push.py`

**Interfaces:**
- Consumes: `push.queue` from Task 2.
- Produces:
  - `push.CATEGORIES: tuple[str, ...] = ("messages", "announcements", "events", "forums", "friends", "management")`
  - `push.CATEGORY_OF: dict[str, str]`, mapping each notification kind to its category, following Design decision 5.
  - `push.notification_payload(conn, kind: str, *, actor_id=None, club_id=None, post_id=None, event_id=None) -> dict` → `{"title": "ClRUb", "body": str, "url": str, "tag": str}`. The tag is `f"{kind}:{post_id or event_id or club_id or actor_id}"`.
  - `push.notification_mutes(kind: str, *, club_id=None, post_id=None) -> list[tuple[str, str]]`. It returns:
    - always `("category", CATEGORY_OF[kind])`
    - plus `("club", club_id)` when the kind is `announcement` or `event_new`
    - plus `("post", post_id)` when the kind is `comment` or `reply`
  - `push.message_payload(conn, conversation, author_id: str, as_club: bool, body: str) -> dict`, the same shape with `url="/inbox"` and `tag=f"conversation:{conversation['id']}"`. Its mutes are `[("category", "messages"), ("conversation", conversation["id"])]`.
  - `push.preview(text: str) -> str`: collapse whitespace, and if longer than 100 characters, cut to 100 and add `…`.
  - `messaging.message_recipients(conn, conversation, author_id: str, as_club: bool) -> list[str]`
- Notification text (body; the title is `ClRUb`):

| kind | body |
|---|---|
| comment | `{actor} commented on your post` |
| reply | `{actor} replied in a discussion you joined` |
| announcement | `{club} posted an announcement` |
| event_new | `{club} added an event` |
| event_changed | `The time or place changed for an event on your list` |
| event_cancelled | `An event on your list was cancelled` |
| event_back | `A cancelled event on your list is back on` |
| friend_request | `{actor} sent you a friend request` |
| friend_accepted | `{actor} accepted your friend request` |
| manager_added | `{actor} made you a manager of {club}` |

- Message text:

| conversation | title | body |
|---|---|---|
| direct | `{author}` | `{preview}` |
| group | `{conversation name or "Group chat"}` | `{author}: {preview}` |
| club, student writes | `{club}` | `{author}: {preview}` |
| club, `as_club` reply | `{club}` | `{preview}` |

  Names come from `users.display_name` and `json.loads(clubs.payload)["name"]`. A missing name becomes `Someone`. Titles and bodies are cut to 120 characters.

- Recipients:
  - **direct:** the other of `starter_id`/`other_id`
  - **group:** `conversation_members` other than the author
  - **club, student writes:** the club's `officers` other than the author
  - **club, `as_club`:** `[starter_id]`
  - Then drop anyone for whom `is_blocked(conn, author_id, uid)` is true.

- [ ] **Step 1: Write the failing tests.** Use the real routes and the helpers from `test_messaging` (`dm`, `ask`, `own`), and `mute()` from Task 2. Give each recipient a distinct endpoint, and map endpoint to user to check who received what.

```python
def test_direct_message_pushes_with_a_preview(api):   # title "Student 1", body "Hi!", url "/inbox"
def test_long_messages_are_previewed_in_100_characters(api):  # 300-char message → body == text[:100] + "…"; newlines become spaces
def test_group_and_club_messages_reach_the_right_people(api):  # group: every member but the author, body "Student 1: …"; student→club: every manager, title = club name; manager reply: only the student
def test_message_pushes_skip_the_author_and_blocked_people(api):  # the author's own device gets nothing; a group member who blocked the author gets nothing
def test_notifications_push_with_inbox_wording_and_links(api):
    # friend request → body "Student 1 sent you a friend request", url "/u/s1"
    # comment on B's forum post → url f"/forums/{post_id}"
    # manager adds B → url "/clubs/chess"
def test_mutes_and_categories_silence_only_what_they_name(api):
    # B follows chess and RSVPs to the "meetup" event; B mutes ("club", "chess").
    # Chess manager posts an announcement → no push to B. Chess manager cancels "meetup" → B DOES get a push.
    # B mutes ("category", "friends") → friend request: no push; a DM to B still pushes.
    # B's GET /api/inbox still lists the announcement and the friend request (muting is push-only).
def test_long_names_are_cut_to_120_characters(api):  # 200-char display name → len(title) <= 120 and len(body) <= 120
```

- [ ] **Step 2: Run the tests to confirm they fail.**
Run: `.venv/bin/python -m pytest backend/tests/test_push.py -q`
Expected: FAIL, because `sender.sent` is empty.

- [ ] **Step 3: Implement it.**
  - In `notify()`, after the insert loop, if `users` is not empty call `push.queue(users, push.notification_payload(...), push.notification_mutes(...))`.
  - At the end of `insert_message`, call `push.queue(message_recipients(...), push.message_payload(..., body), [("category", "messages"), ("conversation", conversation["id"])])`.
  - `push.py` must not import `messaging`, to avoid a circular import.

- [ ] **Step 4: Run the tests to confirm they pass.**
Run: `.venv/bin/python -m pytest backend/tests -q`
Expected: everything passes, including the existing messaging and social tests.

---

### Task 4: Category and mute endpoints

**Files:**
- Modify: `backend/push.py` (inside `register`)
- Test: `backend/tests/test_push.py`

**Interfaces:**
- Consumes: the `push_mutes` table (Task 1), `push.CATEGORIES` (Task 3), and the `participant` argument of `register` (Task 1).
- Produces. All routes require sign-in, and all return the same **preferences** object:

```json
{"categories": {"messages": true, "announcements": true, "events": true, "forums": true, "friends": true, "management": true},
 "muted": {"club": ["chess"], "conversation": [], "post": []}}
```

  - `GET /api/push/preferences`
  - `PUT /api/push/categories/{category}` with body `{"enabled": bool}`. Turning a category off inserts `("category", name)` into `push_mutes`, and turning it on deletes it. An unknown category gives 422.
  - `PUT /api/push/mutes/{kind}/{target_id}` mutes, and `DELETE /api/push/mutes/{kind}/{target_id}` unmutes. `kind` must be one of `club`, `conversation`, `post`, or the response is 422.
    - When muting, the target must exist: the club (404 `Club not found`), the forum post (404 `Discussion not found`), or a conversation the caller is in (`participant(conn, id, user_id)`, which 404s otherwise).
    - Unmuting never checks existence, so students can clear mutes for things that were deleted.

- [ ] **Step 1: Write the failing tests.**

```python
def test_preferences_start_with_everything_on(api):        # GET → all six categories true, all muted lists []
def test_category_switches_round_trip(api):                 # PUT events {"enabled": false} → categories.events is False; PUT true → True; PUT "spam" → 422
def test_mute_and_unmute_a_club_and_a_thread(api):          # PUT club/chess → muted.club == ["chess"]; DELETE → []; PUT club/nope → 404; same for a real forum post id
def test_only_participants_can_mute_a_chat(api):            # A DMs B; C's PUT conversation/<id> → 404; B's → 200 and listed
def test_preferences_require_sign_in(api):                  # GET /api/push/preferences signed out → 401
```

- [ ] **Step 2: Run the tests to confirm they fail.**
Run: `.venv/bin/python -m pytest backend/tests/test_push.py -q`
Expected: FAIL with 404 responses, because the routes don't exist yet.

- [ ] **Step 3: Implement the routes in `push.register`.** Mutes are idempotent: use `ON CONFLICT DO NOTHING` on insert, and a plain `DELETE`.

- [ ] **Step 4: Run the tests to confirm they pass.**
Run: `.venv/bin/python -m pytest backend/tests -q`
Expected: everything passes.

---

### Task 5: Real sender, dependencies and configuration

**Files:**
- Modify: `backend/push.py`
- Modify: `backend/app.py` (`create_app` default for `push_sender`)
- Modify: `backend/requirements.txt`, `backend/pyproject.toml`, `.env.example`, `docs/DEVELOPMENT.md` (environment section near lines 102–110)
- Test: `backend/tests/test_push.py`

**Interfaces:**
- Produces:
  - `push.webpush_sender(private_key: str, subject: str) -> Callable[[dict, str], int]`. It calls `pywebpush.webpush(subscription_info=..., data=..., vapid_private_key=..., vapid_claims={"sub": subject}, ttl=86400, timeout=5)`. It returns the response's status code. On `WebPushException`, it returns `exc.response.status_code` if there is a response, otherwise `0`.
  - The `create_app` default: when `push_sender is None` and `VAPID_PRIVATE_KEY`, `VAPID_PUBLIC_KEY` and `VAPID_SUBJECT` are all set, use `webpush_sender(VAPID_PRIVATE_KEY, VAPID_SUBJECT)`. Otherwise there is no sender.
- Environment variables (API project only):
  - `VAPID_PUBLIC_KEY`
  - `VAPID_PRIVATE_KEY`
  - `VAPID_SUBJECT`, for example `mailto:<support address>`

- [ ] **Step 1: Write the failing test.** The private key must be in the raw base64url format that `npx web-push generate-vapid-keys` prints.

```python
def test_webpush_sender_signs_with_web_push_cli_keys(monkeypatch):
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
    b64 = lambda data: base64.urlsafe_b64encode(data).rstrip(b"=").decode()
    raw = b64(ec.generate_private_key(ec.SECP256R1()).private_numbers().private_value.to_bytes(32, "big"))
    seen = {}
    def fake_post(url, data=None, headers=None, timeout=None, **_):
        seen.update(url=url, headers=headers, timeout=timeout); return SimpleNamespace(status_code=201, text="")
    monkeypatch.setattr(requests, "post", fake_post)
    p256dh = b64(ec.generate_private_key(ec.SECP256R1()).public_key().public_bytes(Encoding.X962, PublicFormat.UncompressedPoint))
    keys = {"p256dh": p256dh, "auth": b64(os.urandom(16))}
    status = push.webpush_sender(raw, "mailto:test@example.com")({"endpoint": "https://fcm.googleapis.com/fcm/send/x", "keys": keys}, '{"title":"ClRUb"}')
    assert status == 201 and seen["url"].startswith("https://fcm.googleapis.com/") and seen["headers"]["Authorization"].startswith("vapid ")
```

- [ ] **Step 2: Install, pin, and confirm the test fails.**
Run: `.venv/bin/pip install pywebpush`, then pin the installed version (`.venv/bin/pip show pywebpush`) as `pywebpush==<version>` in both `backend/requirements.txt` and `backend/pyproject.toml`. Then run `.venv/bin/python -m pytest backend/tests/test_push.py -q`.
Expected: FAIL, with `module 'backend.push' has no attribute 'webpush_sender'`.

- [ ] **Step 3: Implement `webpush_sender` and the `create_app` default.**
  - If pywebpush rejects the raw key string, decode it and pass `py_vapid.Vapid.from_raw(decoded_bytes)` as `vapid_private_key`.
  - If pywebpush doesn't go through `requests.post`, patch whatever HTTP call it does make (check its source in `.venv`). The assertion stays the same.
  - Add the three variables to `.env.example` with empty values, a comment, and the generation command `npx web-push generate-vapid-keys`.
  - In `docs/DEVELOPMENT.md`, document them under the API project's settings.

- [ ] **Step 4: Run the tests to confirm they pass.**
Run: `.venv/bin/python -m pytest backend/tests -q`
Expected: everything passes, including `test_deploy_dependencies_match_local_requirements`.

---

### Task 6: Installable app (manifest, icons, service worker)

**Files:**
- Create: `app/manifest.ts`, `app/apple-icon.png` (180×180), `public/icons/icon-192.png`, `public/icons/icon-512.png`, `public/sw.js`, `lib/push.ts` (only `registerServiceWorker` in this task)
- Modify: `next.config.ts` (add `headers()` for `/sw.js`), `components/campus-app.tsx` (one `useEffect` that calls `registerServiceWorker()`)

**Interfaces:**
- Produces:
  - `registerServiceWorker(): Promise<ServiceWorkerRegistration | null>` in `lib/push.ts`. It registers `/sw.js` with `{scope: '/', updateViaCache: 'none'}`, and returns `null` when `'serviceWorker' in navigator` is false.
  - The service worker accepts push data of the form `{title, body, url, tag}`, the payload from Task 3.
- Manifest values:
  - `name: 'ClRUb'`, `short_name: 'ClRUb'`
  - `description`: the same text as `metadata.description` in `app/layout.tsx`
  - `start_url: '/'`, `display: 'standalone'`
  - `background_color: '#ffffff'`, `theme_color: '#ffffff'`
  - `icons`: the two PNGs in `public/icons/`, `purpose: 'any'`
- Service worker behavior:
  - **`push`:** `showNotification(title, {body, tag, icon: '/icons/icon-192.png', badge: '/icons/icon-192.png', data: {url}})`
  - **`notificationclick`:** close the notification. Focus an open ClRUb window and navigate it to `data.url`, or `clients.openWindow(data.url)` if none is open. Wrap this in `event.waitUntil`.
  - The service worker has no `fetch` handler, so it never caches pages.
- `/sw.js` headers: `Cache-Control: no-cache, no-store, must-revalidate` and `Content-Type: application/javascript; charset=utf-8`.

- [ ] **Step 1: Read the Next.js docs listed in Global Constraints.**

- [ ] **Step 2: Make the PNG icons from `app/icon.svg`.** On macOS: `qlmanage -t -s 512 -o /tmp app/icon.svg`, then `sips -z 512 512`, `-z 192 192` and `-z 180 180` into the three target paths. Any image editor is fine as long as the sizes are exact.
Check: `sips -g pixelWidth -g pixelHeight public/icons/*.png app/apple-icon.png` shows 512, 192 and 180.

- [ ] **Step 3: Implement the manifest, `sw.js`, headers and registration** as specified above.

- [ ] **Step 4: Verify.**
Run: `pnpm typecheck && pnpm build`
Expected: both pass. The build output lists `/manifest.webmanifest`.
Then run `pnpm dev`, open http://127.0.0.1:3000 in Chrome, and check DevTools → Application:
- **Manifest:** name ClRUb, both icons load, no errors.
- **Service workers:** `/sw.js` is activated.
- The page source contains `<link rel="apple-touch-icon"`.

---

### Task 7: Notifications card in Profile

**Files:**
- Create: `components/push-settings.tsx`
- Modify: `lib/push.ts`, `lib/api.ts` (types), `components/profile.tsx` (render `<PushSettings/>` right above `<AccountSettings …/>` at line 99), `components/campus-app.tsx` (`logout` at line 254, and the account-deleted handler)

**Interfaces:**
- Consumes: the endpoints from Tasks 1 and 4, and Task 6's `registerServiceWorker`.
- Produces in `lib/api.ts`:
  - `export type PushConfig = {public_key: string | null}`
  - `export type PushCategory = 'messages' | 'announcements' | 'events' | 'forums' | 'friends' | 'management'`
  - `export type MuteKind = 'club' | 'conversation' | 'post'`
  - `export type PushPreferences = {categories: Record<PushCategory, boolean>; muted: Record<MuteKind, string[]>}`
- Produces in `lib/push.ts`:
  - `type PushState = 'unsupported' | 'install-first' | 'blocked' | 'off' | 'on'`
  - `pushConfig(): Promise<PushConfig>`, cached at module level after the first call.
  - `pushState(): Promise<PushState>`:
    - `install-first` when the device is iOS/iPadOS and not running standalone (`matchMedia('(display-mode: standalone)')` or `navigator.standalone`)
    - `unsupported` when the service worker or `PushManager` is missing
    - `blocked` when `Notification.permission === 'denied'`
    - otherwise `on` or `off`, depending on whether `pushManager.getSubscription()` returns a subscription
  - `enablePush(publicKey: string): Promise<void>`: request permission, `subscribe({userVisibleOnly: true, applicationServerKey})` with the base64url key converted to `Uint8Array`, then `PUT /push/subscription` with `subscription.toJSON()`
  - `disablePush(): Promise<void>`: `DELETE /push/subscription` with `{endpoint}`, then `subscription.unsubscribe()`
  - `forgetDevicePush(): Promise<void>`: only `subscription.unsubscribe()`, with errors ignored. The server already clears the rows on sign-out and account deletion.
  - `loadPushPreferences(): Promise<PushPreferences>`, cached at module level.
  - `setCategory(category: PushCategory, enabled: boolean): Promise<PushPreferences>` and `setMuted(kind: MuteKind, id: string, muted: boolean): Promise<PushPreferences>`. Both update the cache and notify subscribers.
  - `subscribePushPreferences(listener: (p: PushPreferences) => void): () => void`, so Task 8's mute buttons and this card stay in sync.
- Card layout and copy:
  - **Heading:** "Notifications"
  - **This device:**
    - **`off`:** "Get notifications on this device for the things you choose below." Button: "Turn on".
    - **`on`:** "Notifications are on for this device." Button: "Turn off".
    - **`blocked`:** "Notifications are blocked for ClRUb. Allow them in your browser or phone settings, then come back."
    - **`install-first`:** "To get notifications on iPhone, add ClRUb to your Home Screen: tap Share, then Add to Home Screen, and open it from there."
    - **`unsupported`:** "This browser can't show notifications."
  - **"Notify me about":** six labelled switches in the order and with the labels from Design decision 5. They're shown whenever the student is signed in and push is configured, because the settings apply to all their devices. Each switch saves immediately and is disabled while saving.
  - **Muted summary:** a fine-print line such as "Muted: 2 clubs, 1 chat, 0 discussions. Unmute them from the club, chat, or discussion." It's hidden when nothing is muted.
  - The whole card renders nothing while loading, or when `public_key` is `null`. Errors show with the `ErrorMessage` component `profile.tsx` already uses.

- [ ] **Step 1: Implement the types, `lib/push.ts` and `PushSettings`, and place the card in Profile.** Use the existing `surface` and `button` class names so the card matches the Privacy and account card. Use native `<input type="checkbox" role="switch">` with visible labels.

- [ ] **Step 2: Clear this device on sign-out and deletion.** In `logout()`, `await forgetDevicePush()` before `post('/auth/logout')`. Do the same in the handler passed as `onDeleted`.

- [ ] **Step 3: Verify the types and build.**
Run: `pnpm typecheck && pnpm build`
Expected: both pass.

- [ ] **Step 4: Verify on desktop Chrome.**
  1. Generate keys: `npx web-push generate-vapid-keys`.
  2. Put them and `VAPID_SUBJECT` in `.env`, then restart with `python3 scripts/dev.py`.
  3. Sign in as student A. Profile → Notifications → Turn on, and allow permission.
  4. In a second browser profile, sign in as B and send A "hello there".

  Expected: a system notification reads "Student B — hello there", and clicking it opens `/inbox`.

  Then:
  - Switch Messages off → send again → no notification. The Inbox still shows the message.
  - Switch Messages back on → Turn off → send again → no notification.
  - Turn on → sign out → send again → no notification.

---

### Task 8: Mute buttons on clubs, chats and forum threads

**Files:**
- Create: `components/mute-button.tsx`
- Modify:
  - `components/detail-dialogs.tsx`: in `ClubDetail`, next to the Follow button at line 26, only when `signedIn`
  - `components/inbox.tsx`: in the `Thread` header, next to "Add people" at line 158
  - `components/forums-panel.tsx`: in `.forum-thread-actions` at line 353, only for signed-in viewers

**Interfaces:**
- Consumes: `pushConfig`, `loadPushPreferences`, `setMuted` and `subscribePushPreferences` from Task 7.
- Produces: `export function MuteButton({kind, id}: {kind: MuteKind; id: string})`.
  - It renders nothing until preferences load, or when `public_key` is `null`.
  - **Not muted:** a `BellOff` icon and "Mute".
  - **Muted:** a `Bell` icon and "Unmute".
  - `aria-pressed` reflects the muted state. Use a `title`/`aria-label` that says what it does: "Mute notifications from this club", "…from this chat" or "…from this discussion".
  - After a change, show a toast through the existing `notify` pattern if one is in reach. Otherwise the button's label change is enough.

- [ ] **Step 1: Implement `MuteButton` and place it in the three spots.** Use `button button-secondary button-small`, the same classes as "Add people" in `inbox.tsx`.

- [ ] **Step 2: Verify the types and build.**
Run: `pnpm typecheck && pnpm build`
Expected: both pass.

- [ ] **Step 3: Verify in the browser.** Use the two accounts from Task 7, with A's notifications on.
  - **Chat:** A mutes the chat with B → B messages A → no notification, but the message shows in A's Inbox with an unread count. Unmute → the next message notifies.
  - **Club:** A follows and mutes Chess Club → a Chess manager posts an announcement → no notification, and the Profile card shows "Muted: 1 club…". Unmuting from the club page brings the count back to 0, and the Profile card updates without a reload.
  - **Forum thread:** A mutes their own forum post → B comments → no notification.

---

### Task 9: Unread badge on the app icon

The installed app shows the student's unread total (unread messages plus unread notifications, the same number as the Community tab badge) on its icon. Browsers with the Badging API support this: installed apps on iOS 16.4+ and on desktop Chrome and Edge. Elsewhere it does nothing. The page sets the badge while it's open, and each push carries the recipient's current count so the badge updates while the app is closed.

**Files:**
- Modify:
  - `backend/messaging.py`: move `unread_counts` (line 359) out of `register` to module level, unchanged.
  - `backend/push.py`: the `deliver` signature
  - `backend/app.py`: the `deliver` call in the middleware
  - `public/sw.js`, `lib/push.ts`
  - `components/campus-app.tsx`: one `useEffect` near `unreadTotal` (line 136)
- Test: `backend/tests/test_push.py`

**Interfaces:**
- Consumes: `deliver` from Task 2, and the service worker from Task 6.
- Produces:
  - `messaging.unread_counts(conn, user_id) -> {"messages": int, "notifications": int}` at module level. `register` keeps using it.
  - `push.deliver(store, items, sender, unread_total: Callable[[conn, str], int] | None = None)`. When `unread_total` is given, every payload sent to a user gets `"badge": unread_total(conn, user_id)`. The count is computed once per user per delivery, in the same connection that loads the subscriptions.
  - The middleware passes `lambda conn, uid: sum(messaging.unread_counts(conn, uid).values())`.
  - `syncAppBadge(count: number): void` in `lib/push.ts`. When `'setAppBadge' in navigator`, it calls `setAppBadge(count)` for a count above 0 and `clearAppBadge()` for 0. Otherwise it does nothing.
  - Service worker: on `push`, if `data.badge` is a number and `self.navigator.setAppBadge` exists, set or clear the badge the same way. Include that promise in the same `event.waitUntil` as `showNotification`.
  - `campus-app.tsx`: `useEffect(() => syncAppBadge(user ? unreadTotal : 0), [user, unreadTotal])`. This sets the badge whenever the count changes, and clears it on sign-out.
- Muted pushes aren't sent, so they don't update the badge while the app is closed. The badge catches up the next time a push arrives or the app is opened.

- [ ] **Step 1: Write the failing test, and update the Task 2 assertions.** The ping-route tests now expect `{**PAYLOAD, "badge": 0}`, because a freshly signed-in student has nothing unread.

```python
def test_pushes_carry_the_recipients_unread_total(api):
    # A sends B two DMs → B's pushes carry badge 1, then 2.
    # B reads the conversation (POST /api/conversations/{id}/read), then A sends a friend request
    # → that push carries badge 1 (the friend-request notification only).
```

- [ ] **Step 2: Run the tests to confirm they fail.**
Run: `.venv/bin/python -m pytest backend/tests/test_push.py -q`
Expected: FAIL, because the payloads have no `badge` key.

- [ ] **Step 3: Implement the backend part:** move `unread_counts`, add the `deliver` parameter, and pass it from the middleware.

- [ ] **Step 4: Run the backend tests to confirm they pass.**
Run: `.venv/bin/python -m pytest backend/tests -q`
Expected: everything passes.

- [ ] **Step 5: Implement the frontend part:** `syncAppBadge`, the service worker change, and the `useEffect`.

- [ ] **Step 6: Verify the types, build and badge.**
Run: `pnpm typecheck && pnpm build`
Expected: both pass.
Then install ClRUb from desktop Chrome (address bar → Install ClRUb) and sign in as A with notifications on. Close the app window, and have B send A two DMs.
Expected: the app's Dock icon shows `2`. After opening the app and reading the conversation, the badge clears within a minute (the existing unread poll) or immediately on the next unread update.

---

### Task 10: Privacy policy, records and local end-to-end check

Everything in this task runs on the local machine. Nothing is deployed, and the VAPID keys stay in the git-ignored `.env`.

**Files:**
- Modify: `app/privacy/page.tsx` (the list near line 71 and the retention paragraph at line 92), `docs/VERIFICATION.md` (a new dated section at the top)

- [ ] **Step 1: Update the privacy policy.**
  - Add a list item: "**Push notifications** are off until you turn them on. When you do, we store a delivery address for that device from your browser's push service (Apple, Google, Mozilla, or Microsoft). Notifications say who did what, and message notifications include the first 100 characters of the message, so they may appear on your lock screen. You can choose which kinds you get and mute clubs, chats, and discussions. Muting never hides anything from your Inbox. Turning notifications off, signing out on that device, or deleting your account removes the device's address."
  - Add "push notification settings and device addresses" to the deletion list at line 92.

- [ ] **Step 2: Run a local end-to-end check in desktop Chrome.** Start both servers with `python3 scripts/dev.py` and open http://localhost:3000 (Google sign-in doesn't accept `127.0.0.1`; see `docs/DEVELOPMENT.md`). The browser treats `localhost` as secure, so push works without HTTPS. Record each result in `docs/VERIFICATION.md`.
  - **Install:** Chrome's address bar → Install ClRUb. The app opens in its own window.
  - **Turn on:** in the installed window, turn on notifications. A DM from a second account shows its preview, and clicking it opens Inbox.
  - **Links:**
    - A friend request opens `/u/<netid>`.
    - A club announcement opens the forum post.
  - **Mutes:**
    - A muted club's announcement doesn't notify.
    - A cancellation of an RSVPed event from that muted club still notifies.
  - **Badge:** with the app window closed, two DMs show `2` on the app's Dock icon. Reading them clears it.
  - **Sign out:** after signing out in the installed window, a new DM produces no notification, and the badge is cleared.

- [ ] **Step 3 (optional): Test on an Android phone over USB.**
  1. Connect the phone with USB debugging enabled.
  2. In desktop Chrome, open `chrome://inspect` → Port forwarding, and forward `3000` to `127.0.0.1:3000`.
  3. On the phone, open http://localhost:3000 in Chrome. It counts as a secure address there too, so the install and push checks from Step 2 work.

  An iPhone can't be tested locally, because iOS only allows push for apps installed from an HTTPS site. That check waits until the app is deployed, which is outside this plan.

- [ ] **Step 4: Run the full checks.**
Run: `pnpm typecheck && pnpm build && .venv/bin/python -m pytest backend/tests -q`
Expected: all pass. Write the counts in the VERIFICATION entry.

---

## Not in this plan

These were left out on purpose:
- Offline caching
- A global install banner (the iPhone install steps live in the Notifications card)
- A per-student switch for message previews (previews are always on, as decided)
- Muting individual people outside a chat (blocking already covers this)
- Sending from a queue or cron job
- Committing, deploying to Vercel, and setting the keys in Vercel's environment variables
- Testing on an iPhone, which needs the deployed HTTPS site

Pushes are sent during the request that caused them. For a large club announcement, that request takes longer: about one push-service round trip per 8 subscriptions. If announcements become slow, the next step is to move delivery to a queued job.
