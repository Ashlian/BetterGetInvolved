# Verification record

## Installable app and push notifications — December 3, 2026

Local only: nothing was committed or deployed, and no VAPID keys were created.

- **Backend:** **139 passed, 23 skipped** (Postgres-only cases need an opt-in database). `backend/tests/test_push.py` has 44 tests:
  - subscriptions, sign-out, account switching (including signing in over an old session) and deletion
  - push-service allowlist: metadata IPs, localhost, look-alike hosts, ports, `http`, and URLs that URL parsers read differently (backslashes, spaces, control characters, non-ASCII) are rejected, and every accepted host must match the one the HTTP library sends to
  - delivery after commit only; mutes; dead (404/410) and failing subscriptions
  - notification and message wording, links and recipients (author and blocked people excluded)
  - categories and mutes, the unread badge count
  - one test with real VAPID signing and real encryption, decrypted with the device's key
- **TypeScript and production build:** passed. The build lists `/manifest.webmanifest` and `/apple-icon.png`.
- **Over HTTP (production build with a local API):**
  - the manifest loads with both icons
  - `/sw.js` is served uncached as JavaScript
  - pages link the apple-touch-icon and the manifest
  - `/api/push/config` is `no-store` and returns `null` without keys
  - push writes are 401 when signed out and 403 from another origin
- **Service worker and `lib/push.ts`:** checked in Node with stand-in browser APIs:
  - showing notifications, including bad or off-site links
  - opening and focusing the right window
  - the app badge
  - turning notifications on and off, and the shared-device rules
  - settings caching
- **Unsent drafts:** messages, club questions, forum comments and new posts are kept in the tab's `sessionStorage`, so a reload such as tapping a notification doesn't lose them. `lib/drafts.ts` was checked in Node: per-key storage, nothing kept while signed out, cleared on sign-out and when another student signs in, and broken storage behaves like none. `useDraft` was checked with React server rendering.
- **Independent review:** a fresh reviewer found an allowlist bypass (a backslash made the server's HTTP library read a different host). It was fixed with tests before this entry was finalised.
- **Not yet checked in a real browser:**
  - installing from Chrome
  - permission prompts
  - receiving a notification and clicking it
  - the Dock badge
  - Android over USB

  These need VAPID keys in `.env` and a person at the browser. Follow Task 10 of `docs/superpowers/plans/2026-12-03-pwa-push-notifications.md`.

## Forums update — November 12, 2026

- Optimized Next.js build passed, including `/forums` and `/forums/[id]`; TypeScript passed.
- Backend regression suite: **28 passed, 24 skipped**, including 12 new forum tests. Skipped cases require an opt-in Postgres test database; no external database was accessed.
- Forum checks cover post/comment creation, public-field privacy, search/filter/sort behavior, author/admin permissions, account/club/post deletion cascades, persistence after restart, reports, content limits, and rate limiting.
- Browser visual verification was unavailable: the browser inventory contained no enabled browser surface and native Chrome access timed out. Responsive styles and the six-item compact navigation were reviewed in source.

## Initial prototype checks

Run date: October 22, 2026. Local macOS ARM64 workspace, Node 24.21.0, Python 3.14, Next.js 16.4.2 and React 19.3.1. Direct Python dependencies are pinned; the web dependency resolution is recorded in `pnpm-lock.yaml`.

| Check | Result | Scope |
| --- | --- | --- |
| Next.js optimized production build | Passed | Compilation, TypeScript, root page, club/event dynamic routes, API gateway |
| TypeScript `--noEmit` | Passed | Frontend and API proxy types |
| Targeted Eastern Time conversion | Five cases passed | Normal October time, November standard time, pre-change midnight, rejected spring gap and rejected ambiguous fall hour |
| Backend pytest suite | 14 passed | Authentication/session lifecycle, account ownership/deletion, officer scoping, input validation, duplicate/update/cancel behavior, source-backed FAQ/abstention, filters, persistence and audit regressions |
| Connected application smoke test | 21 passed | Home/club/event HTTP routes, browser-facing gateway, HTTP-only cookies, login persistence, profile/saved state, recommendations, student write denial, FAQ citations, calendar output and cleanup; exercised in development and production servers |
| Frozen dependency lock check | Passed | Offline pnpm frozen-lockfile validation |
| Synthetic AI evaluation | Retired | The sample dataset and evaluation script were removed with the demo. |
| Fixture generator consistency checks | Passed | 28 clubs, 41 events, references, synthetic labels, dates, durations, Eastern DST offsets |
| Browser visual/interaction QA | Blocked | No browser surface was enabled; native Chrome access reported “Computer Use permissions are not granted” |
| External user/assistive-technology testing | Not performed | Requires willing participants and consent |
| Docker/cloud deployment | Not executed | Dockerfiles/Compose provided; no public deployment, Supabase instance or real data integration claimed |

The backend suite emits an upstream AnyIO/Starlette test-client deprecation warning; it does not fail the checks. Standard Node was downloaded from the official nodejs.org distribution into an ignored local tools directory because the app-bundled Node runtime refused the native Next compiler under macOS code-signing restrictions. No OS security settings were changed.

## Reproduce

```bash
pnpm typecheck
pnpm build
.venv/bin/python -m pytest backend/tests -q
```

Start both servers with `python3 scripts/dev.py`, then in another terminal:

```bash
.venv/bin/python scripts/smoke.py
```

The connected smoke test creates and removes one synthetic student account. It does not require or transmit real student data. It requires a running API and frontend, and the tested browser origin must be permitted by the backend.

Automated checks do not establish visual quality, complete accessibility, production readiness, or social impact. Review desktop/mobile layouts in a permitted browser, conduct outside-team task testing, and replace synthetic content with authorized real records before a campus pilot.
