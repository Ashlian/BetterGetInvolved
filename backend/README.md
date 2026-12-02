# Local API

From the repository root:

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r backend/requirements.txt
.venv/bin/uvicorn backend.app:app --host 127.0.0.1 --port 8000
.venv/bin/python -m pytest backend/tests -q
```

Next.js proxies `/api` to the loopback API. Use the web app at
`http://localhost:3000`; browser writes require an allowed `Origin` header.
For command-line writes, pass `Origin: http://localhost:3000` explicitly.

Students sign in with ScarletMail through Google; there are no password accounts. Every
new account is a student. Club managers come from club information, other managers, or
`scripts/manage_clubs.py` (see [docs/DEVELOPMENT.md](../docs/DEVELOPMENT.md)).

Configuration:

- `DATABASE_PATH`: defaults to `backend/local.db`.
- Relative searches ("this weekend") count from today's date in America/New_York.
- `ALLOWED_ORIGINS`: comma-separated exact origins, defaults to localhost and
  127.0.0.1 on ports 3000 and 8000. Includes no wildcard.
- `COOKIE_SECURE`: defaults to 1 (HTTPS only); `scripts/dev.py` sets 0 for local http.

Opaque random session tokens are stored only as SHA-256 digests in SQLite;
HTTP-only SameSite=Lax cookies expire after seven days. Session reads check
expiry, login rotates the browser's old session, logout revokes it, and account
deletion cascades through private preferences, actions, reports and sessions.
All writes enforce exact allowed Origins. Per-client in-memory limits cover
authentication (15/min), FAQ retrieval (25/min) and general routes (300/min).
These rate limits are per process; production needs a shared limiter, trusted
reverse proxy configuration, identity verification/recovery, migrations, managed
secrets, backups, and an operational incident process.

Club and event public text is indexed with local TF-IDF (unigrams/bigrams) and
TruncatedSVD LSA (up to 64 dimensions, limited by corpus size), fixed random seed
42 and normalized dense vectors. The fitted index is cached in memory until the
public catalog changes. Hybrid scores are 55% lexical and 45% LSA cosine;
they are similarities, not calibrated confidence or match percentages. The
small documented synonym dictionary in `search.py` expands common campus
vocabulary before indexing. LSA learns from the club catalog, so it has limited
paraphrase understanding and is not a pretrained language model.

Search extracts campus, beginner, free, relative/ISO dates and before/after
AM/PM time constraints deterministically. Relative weeks use the remaining
current week or the next Monday–Sunday; weekends use the upcoming Saturday–Sunday
or the remaining current weekend. Event dates and time constraints use New York
time. Exact filter parameters combine with the topic query. Class schedule
availability, travel time, arbitrary price ranges and unrecognized natural
language constraints are not inferred. Recommendations use private explicit
interests/goals and followed club interests, a small campus/beginner preference,
and a soft category-diversity penalty. Dismissed clubs are excluded.

FAQ answers are retrieved verbatim from this club's structured FAQ records,
with a source title, internal club URL and quoted excerpt. The question and
answer text are scored separately (65% question, 35% full passage TF-IDF), with
minimum score/content-word coverage and instruction-injection refusal. Unknown
questions abstain. No generative model, prompt execution, private-user context,
or external fetch participates in answering. Source records must still be
reviewed by accountable club administrators before any real-world use.
When an officer changes schedule, location, dues or eligibility fields, matching
generic FAQ passages are synchronized from those fields in the same transaction;
equipment and safety FAQs remain separately authored.
