# Developing KnightLyfe

This guide is for people working on KnightLyfe's code. If you just want to use the site, see the [README](../README.md).

KnightLyfe is a Next.js site (App Router, React, TypeScript) and a FastAPI backend. Data lives in Supabase Postgres when `DATABASE_URL` is set, otherwise in a local SQLite file. The site's `/api` route forwards to the backend so cookies stay same-origin.

## Running it locally

Requirements: Node.js 20.9+ (24 LTS recommended), pnpm 10, Python 3.12+.

```bash
corepack enable
pnpm install --frozen-lockfile
python3 -m venv .venv
.venv/bin/python -m pip install -r backend/requirements.txt
cp .env.example .env        # then fill in DATABASE_URL and GOOGLE_CLIENT_ID
python3 scripts/dev.py
```

On Windows, create the environment with `py -m venv .venv` and use `.venv\Scripts\python` (for example `.venv\Scripts\python scripts\dev.py`). The launcher starts both servers and stops them with Ctrl+C. Open **http://localhost:3000**; Google sign-in doesn't accept `127.0.0.1`. API documentation is at http://127.0.0.1:8000/docs.

Signing in needs a Google OAuth client ID (below). There are no built-in test accounts.

After pulling changes that touch `package.json`, run `pnpm install --frozen-lockfile` again.

## Data

- **Clubs** come from public organization profiles on The Arc, built by `scripts/build_rutgers_clubs.py` and loaded with `scripts/import_rutgers_clubs.py`. The catalog file `data/rutgers_clubs.json` is **not in Git** because it contains students' contact emails. Use the shared Supabase database, or get the file privately from the team. Without either, the app starts with no clubs.
- **Rutgers events** come from Rutgers getINVOLVED and Rutgers Recreation through [Scarlet Sync](https://scarletsync.app/support/developer-connectors) (`backend/live_events.py`), refreshed every three hours locally and by a daily cron on Vercel. Set `LIVE_EVENTS_SYNC=0` to run offline.
- **Student Affairs events** come from studentaffairs.rutgers.edu's public Drupal JSON:API (`backend/studentaffairs_events.py`), refreshed on the same schedule. The API is undocumented, so treat it as something that can break. Requests must include `filter[status]=1`: without it, unpublished drafts sort first and anonymous requests get an empty page that looks like a broken API. Each event's `field_link` is its "More info" link (often Instagram); descriptions are HTML, cleaned with `nh3` to paragraphs, lists, emphasis and links before they're stored. There is no structured location or category, so the location comes only from a "Location: ..." line in the description. Each feed keeps its own state in `sync_state` (`live_events`, `live_events:studentaffairs`): one failing keeps its last good copy and doesn't affect the other, and `/api/live/status` reports both. A listing both feeds carry (same title and start) is shown once.
- **Club events** are posted by club managers in the app (`events` table).
- **Adding a club by hand:** `scripts/manage_clubs.py add data/clubs/amogus-club.json` (see that file for the format).
- **Logos:** list `{name, profile_url, image_url}` entries in a JSON file and run `scripts/import_club_logos.py <file> --dry-run`, then without `--dry-run`.

The retired demo mode is gone. On startup the backend deletes anything it left behind: clubs marked `verification: "demo"` and their events, the two shared demo logins, and the demo flag on events (`remove_demo_data` in `backend/app.py`).

## Logo and icons

The KnightLyfe logo is `docs/brand/knightlyfe-logo.png` (819×819), recoloured to the app's scarlet (`#cc0033`, the `--accent` colour) from `knightlyfe-logo-original.jpeg`. The icons are resized copies of it: `app/icon.png` (browser tab, 256px), `app/apple-icon.png` (iPhone home screen, 180px), `public/icons/icon-192.png` and `icon-512.png` (installed app), and `icon-maskable-192.png` and `icon-maskable-512.png` (Android, which crops icons to a circle or other shape: scarlet to the edges, with the knight inside the central circle of 80% width that is never cropped). `public/icons/badge-96.png` is the notification badge: Android shows only its transparency, so it's the helmet in white on a transparent background. Regenerate all of them together when the logo changes.

## Signing in with ScarletMail

The backend verifies Google's signed ID token and accepts only verified accounts on the ScarletMail Workspace domain (the token's `hd` claim must be `scarletmail.rutgers.edu`). Set up an OAuth client once:

1. In [Google Cloud Console](https://console.cloud.google.com/), create a project.
2. Open **Google Auth Platform** (OAuth consent screen). Choose **External**, name the app, add a support email. The default `openid`, `email`, and `profile` scopes are all the app needs. Publish the app; while it's in *Testing*, only listed test users can sign in.
3. Under **Clients**, create an **OAuth client ID** of type **Web application**. Add **Authorized JavaScript origins**: `http://localhost`, `http://localhost:3000`, and your public `https://` address.
4. Put the client ID in `.env` as `GOOGLE_CLIENT_ID=...` (it isn't a secret) and restart.

`ALLOWED_EMAIL_DOMAINS` (comma-separated) changes the accepted domains. Every account gets a NetID (the part of its address before the @), its public identifier (`backend/social.py`).

## Using Supabase

1. In Supabase, choose **Connect** and copy the **Session pooler** connection string. Replace `[YOUR-PASSWORD]` with the database password, URL-encoding special characters (`@` as `%40`).
2. Set `DATABASE_URL` in `.env`. Never commit `.env`.
3. Start the app. The backend creates and migrates its tables on startup; `/api/health` reports `"database": "postgres"`.

Supabase is used only as Postgres: the backend keeps its own accounts and authorization, and every table has row-level security enabled with no policies, so Supabase's public Data API can't read them. Set `TEST_DATABASE_URL` to run the API tests against Postgres too; each test uses a temporary schema that's dropped afterwards.

## Club managers

Managers are stored in `officers` (accounts) and `club_owner_invites` (addresses that get access on first sign-in).

- On startup, every ScarletMail address found in a club's information becomes a manager of that club (`Store.scan_club_managers`). Each address is used once per club (`club_manager_sources`), so someone who's removed isn't added back.
- Managers add and remove managers by NetID in the app (`/api/officer/clubs/{id}/managers`).
- Admins can also use the command line:

```bash
.venv/bin/python scripts/manage_clubs.py grant amogus-club sm3584 ap2999
.venv/bin/python scripts/manage_clubs.py revoke amogus-club ap2999
.venv/bin/python scripts/manage_clubs.py owners amogus-club
```

## How search and recommendations work

- **Club graph** (`backend/graph.py`): clubs, topics, tags, and categories, linked by the topics clubs mention, their tags and category, and similar descriptions (TF-IDF + LSA). Stored in `graph_edges` and rebuilt when club content changes; `scripts/build_club_graph.py` builds it ahead of time. Live edges come from follows, saves, and passes, plus "followed together" links between clubs that at least three people follow.
- **For you** is a personalized PageRank walk from a student's followed and saved clubs and the topics matching their interests and major (`GET /api/for-you`).
- **Plain-language search** (`GET /api/search/clubs`) reads a query three ways: the topics it names (`backend/topics.py`, about 110 campus topics with their synonyms), clubs whose own words match, and a short graph walk from both. Campus, free, and beginner-friendly stay hard filters. Teach it new words by editing `topics.py`.
- **Quick answers** on club pages are extractive: they quote the club's own published Q&A and say when the answer isn't there. No generative model is involved.
- **Orbit** places events with `lib/campus-places.ts`, a table of 339 Rutgers places with coordinates from OpenStreetMap and Rutgers' georeferenced campus maps.

## Checks

```bash
pnpm typecheck
pnpm build
.venv/bin/python -m pytest backend/tests -q
```

The tests use fixed sample clubs and sign in through a stand-in for Google. With both servers running, `scripts/smoke.py` checks the browser-facing API connection.

## Deploying to Vercel

The site deploys as **two Vercel projects from this repository**: the Next.js site and the Python API. Visitors only talk to the site; its `/api` route forwards to the API with a shared secret, and the API refuses anything without it.

**API project:** Root Directory `backend` (entry point `vercel_app:app`, Python 3.12, from `backend/pyproject.toml`). Environment variables:

| Name | Value |
|---|---|
| `DATABASE_URL` | Supabase **Transaction pooler** string (port 6543) |
| `GOOGLE_CLIENT_ID` | the OAuth client ID |
| `ALLOWED_EMAIL_DOMAINS` | `scarletmail.rutgers.edu` |
| `PROXY_SECRET` | a long random string, the same in both projects |
| `CRON_SECRET` | another long random string, the same in both projects |
| `DB_POOL_MAX` | `3` |
| `VAPID_PUBLIC_KEY`, `VAPID_PRIVATE_KEY` | the key pair from `npx web-push generate-vapid-keys` (optional: without them, phone notifications are off) |
| `VAPID_SUBJECT` | `mailto:` followed by the support address |

**Site project:** Root Directory is the repository root. Set `API_URL` to the API's production URL, the same `PROXY_SECRET` and `CRON_SECRET`, and `NEXT_PUBLIC_SUPPORT_EMAIL` (shown in the footer and the privacy policy; read at build time). `vercel.json` schedules `/api/cron/live-events` daily.

**Google:** add the site's URL under **Authorized JavaScript origins**.

On Vercel, the first request after a quiet period takes a few seconds while the club graph loads; rate limits and the 30-second catalog cache are per function instance; and Rutgers events refresh when the cron runs.

## Environment variables

All are listed in [.env.example](../.env.example). `API_URL` is the backend for the site's proxy. `DATABASE_URL` selects Supabase; without it, `DATABASE_PATH` is the SQLite file. `ALLOWED_ORIGINS` lists exact browser origins allowed to write. `COOKIE_SECURE` defaults to 1; `scripts/dev.py` sets it to 0 for local http. `VAPID_PUBLIC_KEY`, `VAPID_PRIVATE_KEY` and `VAPID_SUBJECT` turn on phone push notifications; all three are needed. For a containerized local run, use `docker compose up --build`.

## More

- [Architecture](ARCHITECTURE.md), [API contract](API_CONTRACT.md), [Safety notes](SAFETY.md)
- [Research plan](RESEARCH.md), [Rubric notes](RUBRIC.md), [Verification record](VERIFICATION.md)
