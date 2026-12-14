# ID Delete — Project Context

**Read this first when picking up the project in a new session.** It tells you what's built, what isn't, the decisions already made, and the open ones.

## The Product

**ID Delete** (iddelete.com) is a privacy SaaS positioned like DeleteMe / Optery / Privacy Bee. The pitch: "Wipe yourself off the internet" — scan ~200 people-search data brokers for the user's personal info, submit opt-out requests on their behalf, monitor for re-listings, re-submit quarterly. Subscription pricing ($15-25/mo target). Owner: Carl (wcr1968@gmail.com).

## About Carl

Carl is a quadriplegic solo founder. His preferences:

- **Do it, don't ask.** If you can take the action yourself, take it. Don't ask permission for routine work. He's looking for maximum offloading.
- **He can't easily type long commands or click through many menus.** Give him the *minimum* set of clicks/keystrokes to complete a task.
- **He pushes from his own Git client** because the sandbox can't write to `.git` over the Windows mount. When you need a `git push`, give him the exact command block to paste.
- He uses Windows. Paths use backslashes.

## Tech Stack

- **Frontend:** static HTML + vanilla CSS + vanilla JS. No build step, no framework. PWA shell (manifest.json + sw.js).
- **Backend:** Python 3 + Flask + SQLite (`backend/iddelete.sqlite3`). APScheduler for background jobs (scans, removal queue, monthly digests).
- **Auth:** session cookies (`ey_session`, HttpOnly, SameSite=Lax). PBKDF2 password hashing via werkzeug.
- **Hosting:** Railway (production). Auto-deploys from `main` branch on GitHub push. The service is called `web` in Railway.
- **Domain & DNS:** Cloudflare. Apex `iddelete.com` is the canonical host. `www.iddelete.com` 301-redirects to apex via a Cloudflare Dynamic Redirect Rule.
- **CAPTCHA:** Cloudflare Turnstile (replaced hCaptcha). Site key + secret key configured as Railway env vars `TURNSTILE_SITEKEY` and `TURNSTILE_SECRET`. Widget runs in **execute mode** (token generated on-demand at submit, not on page load).
- **Email:** Resend (via `backend/mailer/` provider abstraction). Templates in `backend/mailer/templates/`. From-address: `hello@iddelete.com`. DNS records (DKIM/SPF/MX) configured in Cloudflare and verified.
- **Billing:** Stripe scaffold in `backend/stripe_billing.py`. Not wired into a live Stripe account yet. Plan choice is deferred until after first scan on the dashboard (not collected at signup).

## Repo Layout

```
privacy1/
├── index.html, signup.html, login.html, dashboard.html, scan.html,
│   removals.html, settings.html, billing.html, faq.html, pricing.html,
│   how-it-works.html, data-brokers.html, about.html, contact.html,
│   terms.html, privacy.html, forgot-password.html, reset-password.html,
│   dark-web-scan.html             ← all marketing + app pages
├── css/styles.css                  ← single sitewide stylesheet
├── js/
│   ├── app.js                      ← shared frontend helpers + eyAuth
│   ├── api.js                      ← eyBackend bridge to /api/*
│   └── dash-mobile.js              ← mobile dashboard header behavior
├── icons/                          ← PWA icons
├── manifest.json, sw.js            ← PWA shell (network-first HTML)
├── backend/
│   ├── app.py                      ← Flask entrypoint, blueprint registration
│   ├── auth.py                     ← /api/auth/* (signup, login, logout, me, forgot, reset)
│   ├── api.py                      ← /api/* dashboard endpoints
│   ├── db.py                       ← SQLite connection + schema bootstrap
│   ├── security.py                 ← rate limiting + Turnstile verify
│   ├── stripe_billing.py           ← Stripe scaffold (not live)
│   ├── worker.py                   ← APScheduler jobs
│   ├── mailer/                     ← provider abstraction + templates
│   └── scanners/
│       ├── __init__.py             ← registry + run_full_scan()
│       ├── base.py                 ← BaseScanner abstract class
│       ├── search_index.py         ← REAL detection via Brave Search API (on when BRAVE_SEARCH_API_KEY is set)
│       ├── mock.py                 ← fake demo exposures (only when no search key is set)
│       ├── whitepages.py           ← SKELETON ONLY (search returns [])
│       ├── spokeo.py               ← SKELETON ONLY
│       └── beenverified.py         ← SKELETON ONLY
└── darktrace-worker/               ← Cloudflare Worker scaffold for dark-web scan
```

## What's Built vs Not Built

### Built and working

- All marketing pages, auth flow, dashboard UI.
- Signup → automatic mock scan → results displayed on dashboard.
- Password reset email flow via Resend.
- Mobile-optimized dashboard (sidebar collapses to dropdown).
- Cloudflare Turnstile captcha on signup (after extensive debugging — see "Captcha saga" below).
- Service worker with network-first HTML caching (`iddelete-v3` cache).
- Rate limiting on auth endpoints (5/15min per IP).
- Welcome / scan-complete / removal-confirmed / monthly-digest email templates wired to scheduler.
- **Hybrid removal engine (July 2026):**
  - `backend/brokers.py` — directory of ~45 brokers with real opt-out channels (form URL / privacy email / manual), notes, and a `verified` flag (all start unverified — verify each link on first use).
  - `backend/removal_engine.py` — builds CCPA/state-law deletion demand letters as the customer's authorized agent; auto-emails brokers with an email channel. Dry-run unless `EY_LIVE_REQUESTS=1`; NEVER live-sends for `mock-` exposures unless `EY_ALLOW_MOCK_LIVE=1`.
  - `backend/admin.py` + `admin.html` — operator queue at `/admin.html`. Admins = emails in `EY_ADMIN_EMAILS` env var (comma-separated). Each queue item: verify-listing link, opt-out form link, prefilled mailto demand letter, "send via system" button, mark submitted/removed/failed. Marking removed emails the customer.
  - Agent authorization: `POST/DELETE /api/agent/authorize`, `users.agent_authorized_at` (migration 3, which also adds `removal_requests.method`). Dashboard banner prompts customers to authorize.
  - DROP: `drop-guide.html` walks CA customers through privacy.ca.gov/drop setup (dashboard banner shows for state=CA). Brokers must process DROP requests starting Aug 1, 2026.

### Skeleton only — DOES NOT actually work

- **Real-broker scanners** (`whitepages.py`, `spokeo.py`, `beenverified.py`). `search()` returns `[]`. `submit_removal()` is a dry-run unless `EY_LIVE_REQUESTS=1`. They construct guessed POST payloads against the brokers' public opt-out URLs — never tested against live brokers. The brokers' Terms of Use forbid automated access, and most have anti-bot measures.
- **Status checking.** `check_removal_status()` always returns `"pending"`.
- **Stripe billing.** Scaffold only. No live Stripe account connected.
- **Dark web scan** (`dark-web-scan.html` + `darktrace-worker/`). Cloudflare Worker scaffold; no real breach-data API connected.

### Until BRAVE_SEARCH_API_KEY is set, the mock scanner is what makes the dashboard look alive

`backend/scanners/mock.py` populates fake exposures whenever a user signs up. Real users see a populated dashboard but the data is synthetic. **This is the most important thing to understand about the current state of the codebase.**

## Removal Engine — DECIDED (July 2026): Hybrid rights-based engine

Carl chose to build in-house, but as a **legal-rights engine, not scrapers**: (a) admin queue where an operator completes pre-filled opt-outs in 1–2 clicks, (b) automated CCPA deletion-demand emails to brokers with an email channel, (c) California DROP onboarding (state-run platform hits 600+ registered brokers with one request; broker processing mandatory from Aug 1, 2026). White-labeling (Onerep partner API etc.) remains the fallback if volume outgrows the queue. Scrapers (old option 3) remain rejected.

**Before real customers:** (1) register ID Delete as a data-broker-deletion service with CalPrivacy (DELETE Act requirement for CA customers), (2) verify each broker directory link/email on first use (`verified` flags in `backend/brokers.py`), (3) capture a signed agent-authorization document at signup — the current one-click authorize records a timestamp; brokers may demand written proof.

**Real detection — BUILT (Dec 2026), needs API key to switch on.** `backend/scanners/search_index.py` finds real listings by asking the Brave Search API which profile pages each people-search site has published for the customer (`"First Last" City ST site:broker.com`, one query per site, 33 sites). It never touches the broker sites themselves, so no scraping/ToS problem. Matching is deliberately strict (v2, after the first live run on Carl's own name returned ~19 mostly-wrong hits): first + last name must be in the page's own title or URL (not just the snippet), the customer's city must be in the title/URL, the URL must not name a different state, and address/reunion/phone-lookup pages are rejected. A second query per site searches the customer's street address (from `prev_addresses`) and accepts that site's address page for it. Middle name, street or phone in the snippet raise confidence. Listings not re-found on the next scan (and with no removal request sent) are deleted.

- **Switch:** set `BRAVE_SEARCH_API_KEY` in Railway. With the key set, mock scanners are not registered at all, and each user's old `mock-` exposures are deleted on their next scan. Without the key the site stays in mock/demo mode. `/api/health` reports `"detection": "search_index"` or `"mock"`.
- **Cost:** ~33 queries per scan, or ~66 when the customer has a street address on file (about $0.17–$0.33 at $5 per 1,000). Rescans run on the 1st of each month.
- **Limits:** only sees pages the search engine has indexed — "not found" means "no public indexed page", not "broker has nothing". Database-only brokers (Acxiom, LexisNexis, Epsilon, Oracle, Experian) can't be detected and are not scanned; cover them with blanket deletion requests / DROP.
- **Downstream:** real exposures use plain directory slugs (`spokeo`, not `mock-spokeo`), so they flow into the admin queue and the email demand-letter job. Removal confirmation is still manual (operator marks "removed"); automatic re-check on rescan is not built yet.
- **"Is this you?" review (Dec 2026).** A search snippet can't prove a page is the customer (first live run on Carl's own common name: loose matching gave ~19 wrong hits, strict gave 0). So results now come in two grades: `status='found'` only with hard evidence (own street-address page, or name + city + street/phone/middle name); everything else plausible is `status='candidate'` with the page title/snippet stored. The customer answers on scan.html (`POST /api/exposures/<id>/review`, `POST /api/candidates/dismiss-all`); "yes" → `found` (enters the removal flow), "no" → `dismissed` (kept so rescans don't re-ask). Dashboard shows a "possible matches need your review" banner.
- **Blanket deletion requests (Dec 2026).** `removal_engine.ensure_blanket_requests()` files one `kind='blanket'` exposure row per distinct broker channel (36 today — shared networks like PeopleConnect/BeenVerified count once) for any customer who has authorized us as agent, whether or not a listing was found. Runs on authorize and after every scan. Brokers with a privacy email get the demand letter automatically (dry-run until `EY_LIVE_REQUESTS=1`); the rest land in the admin queue tagged "blanket request". Shown to the customer on removals.html, never counted as "found".
- **Schema:** migration 4 adds `exposures.kind` ('listing' | 'blanket'), `title`, `snippet`. Statuses now: candidate, dismissed, found, manual, req, gone. `manual` (waiting in operator queue) is shown to customers as queued, not "in progress".
- **Frontend cache:** pages load `js/api.js?v=2` because the service worker serves JS stale-while-revalidate; bump the `?v=` whenever api.js gains a function a page depends on.
- **Not yet done:** aliases / previous cities are not searched; no automatic re-check that a requested listing is gone; marketing numbers on the dashboard ("200+ brokers") are still static text.

## Deployment

- **GitHub repo:** the working folder `C:\Users\wcr19\Documents\Websites\privacy1` is a git repo. Pushes to `main` trigger Railway auto-deploy.
- **Railway service:** `web` (auto-detected from `requirements.txt` + Flask). 1 replica, US West region.
- **Railway env vars** (do NOT commit these):
  - `TURNSTILE_SITEKEY` and `TURNSTILE_SECRET` (Cloudflare Turnstile)
  - `RESEND_API_KEY`, `EY_MAIL_FROM=hello@iddelete.com`
  - `EY_SITE_URL=https://iddelete.com`
  - `COOKIE_SECURE=1` (production)
  - `EY_REAL_SCANNERS=1` would activate the broker scaffolds (currently NOT recommended — they don't work)
  - `EY_LIVE_REQUESTS=1` un-dry-runs removal submissions incl. demand-letter emails (enable only after broker channels verified)
  - `EY_ADMIN_EMAILS=wcr1968@gmail.com` — grants access to /admin.html operator queue (REQUIRED for the queue to work)
  - `EY_ALLOW_MOCK_LIVE=1` would let mock exposures trigger real broker emails (NEVER set this)
  - `BRAVE_SEARCH_API_KEY` — turns on real detection (see "Real detection" above). Not set yet as of Dec 2026.
  - Optional: `EY_RATE_LIMIT_DISABLED=1` for testing
- **Deployment time:** push → Railway redeploy → live in ~30-60 seconds.

## Cloudflare Config

- DNS: A record `iddelete.com` → Railway IP, CNAME `www` → Railway. Proxied through Cloudflare (orange cloud).
- Resend DKIM/SPF/MX records: configured, verified.
- Redirect rule: `www.iddelete.com/*` → `concat("https://iddelete.com", http.request.uri.path)` (Dynamic, 301). NOT Static — must be Dynamic so the placeholder expands.
- Turnstile widget: hostname `iddelete.com`. Site key + secret key live in Railway env vars (NOT in code).

## Known Gotchas

- **Git is NOT installed on Carl's PC (Dec 2026).** Deploys are done by uploading changed files through github.com in Chrome (`/upload/main/<folder>`), which triggers Railway. The local `.git` folder is therefore behind GitHub; treat GitHub `main` as the source of truth. `deploy.bat` does not work.
- **Gunicorn runs 1 worker with 8 threads** (Procfile + railway.json). Do not raise the worker count: each worker starts its own scheduler, which would double every scheduled job (paid search queries, monthly emails).
- **The Windows mount cannot touch `.git/`.** If a sandbox bash leaves `.git/index.lock`, Carl has to `del .git\index.lock` from his terminal. Same for `git push` — sandbox has no credentials.
- **The service worker used to cache everything stale-while-revalidate**, including HTML. Now it's network-first for HTML (cache `iddelete-v3`). If you see stale page behavior again, bump the cache version.
- **Cloudflare Turnstile verify must NOT include `remoteip`.** Behind Railway's proxy chain the IP we'd derive doesn't match the IP that solved the challenge, which Cloudflare flags as soft-fail. Token alone is sufficient — keep it that way.
- **Turnstile must be in execute mode**, not Managed-auto. See `signup.html` for the canonical pattern. Don't regress to auto-solve — it produces stale-token failures on slow mobile networks.
- **Don't use Read on `backend/iddelete.sqlite3`** — it's binary.
- **The `erase_yall.sqlite3` file is the pre-rebrand artifact.** Safe to ignore; `iddelete.sqlite3` is the active DB.
- **`captcha_invalid` with no codes** means either bad secret or non-2xx HTTP from Cloudflare. The diagnostic version of `verify_captcha` in `security.py` now surfaces the exact code.

## Captcha Saga (so you don't relive it)

If captcha fails, the order of investigation is:

1. **Are `TURNSTILE_SITEKEY` and `TURNSTILE_SECRET` both set in Railway and from the SAME widget pair?** Most failures trace to here. Secret key always starts with `0x4AAAAAA...` (~35 chars). Sitekey is similar shape but shorter.
2. **Is the secret key actually a Turnstile secret?** Not a sitekey (frontend), not a leftover hCaptcha key. The backend now refuses anything that doesn't start with `0x` (`captcha_misconfigured`).
3. **Are you testing in a private/incognito tab?** Old service worker can serve stale signup.html. The current sw.js (`iddelete-v3`) uses network-first for HTML to prevent this, but old SW versions may still be installed on devices that visited before the fix.
4. **Look at the alert message.** It includes the exact Cloudflare error code: `captcha_invalid:invalid-input-secret` (wrong secret), `:invalid-input-response` (token issue), `:timeout-or-duplicate` (clock skew or retry race), `:http_403` (network issue).

## Visual / Brand

- Font: Inter (400, 500, 600, 700, 800) via Google Fonts.
- Primary color: indigo `#4f46e5`. Dark text on white sections, white on dark hero sections.
- Wordmark: "ID Delete" set in 700 weight (no logo mark — the `.logo-mark` square was hidden during round 2 polish).
- Mobile breakpoints: `@media (max-width: 880px)` for tablet/below, `(max-width: 540px)` for phones.
- Marketing voice: direct, slightly Texan, no fearmongering. "Wipe yourself off the internet." Trust bullet under hero: "No Credit Card for Free Scan." Dropped older variants like "All y'all."

## When Working on This Project

- **Always Read the file before Editing.** The Cowork harness requires it.
- **Don't create README.md or other docs unless Carl asks.** This `PROJECT_CONTEXT.md` is the one allowed doc — keep it updated when you make structural changes.
- **When changing `sw.js`, bump the cache version** (`iddelete-vN` → `vN+1`). Otherwise users keep the old version forever.
- **When changing captcha flow**, test on real mobile in a private tab. The widget behaves differently on iOS Safari than desktop Chrome.
- **Don't regress to building real scrapers** unless Carl has chosen Path 3 and assembled a team. Until then, the broker scanner skeletons should stay dormant.
- **Don't commit any secret** (API keys, Stripe keys, Turnstile secret). Everything sensitive lives in Railway env vars.
