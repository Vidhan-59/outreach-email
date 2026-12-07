# Project overview: Sheetal Aromatics outreach system

This page explains how the project fits together: what each part does, how data moves between the parts, and where to make changes. For day-to-day usage steps, see [README.md](README.md). For deploying the agent, see [procurement-agent/README.md](procurement-agent/README.md).

## What the project is for

Sheetal Aromatics (Ahmedabad, India, est. 2005) supplies and exports raw materials: aromatic chemicals, pharma intermediates, essential oils, botanical powders and food and pharma ingredients. This project supports cold-email outreach to B2B buyers (manufacturers, formulators, distributors and importers):

1. **Outreach app** (`outreach/`, this folder): one program, online on Vercel (or on the PC). When someone clicks Find leads it finds up to 20 new buyers with a published email and their target products, and adds them to the workbook (kept in Neon). Team members (owners: Shailesh, Vidhan) use its dashboard to compose emails, record sends, replies and outcomes, and keep follow-ups on schedule. Emails are sent manually from their own mailbox.
2. **Procurement contact agent** (`procurement-agent/`, optional): a separate Next.js app (Neon Postgres, Hunter) that finds named buyers at a company. The dashboard can push companies to it and pull contacts back.
3. **`/lead-run`** (`tools/lead_run/`): a manual Claude Code research command. Its rules files (clusters, countries, sanctions, duplicate check, claim check) are shared with the app's daily search. **`/sellbird-leads`** does the same job with SellBird's company search and people reader (`tools/sellbird`, `tools/sellbird_bridge`; see Part 3).

```
┌──────────────── Vercel (or python -m outreach on the PC) ────────────────┐
│  app.py ─ web/wsgi.py ─ web/server.py ⇄ browser dashboard (password login)│
│        └─ search_jobs.py   "Find leads" (no schedule), short steps driven  │
│              │             by the open page                               │
│              ├─ crawler/emailfind  emails for companies on file           │
│              ├─ crawler/seeds      public directories → company websites  │
│              │   or "my Claude"    prompt → claude.ai → answer pasted back│
│              └─ checks (tools/lead_run rules) → crawl → match → score     │
│        workbook.py / leads.py ⇄ storage.py                                │
│                                   │                                       │
│        Neon Postgres: outreach_blobs (the .xlsx + search records),        │
│                       outreach_backups                                    │
└──────────────────────────────────────────────────────────────────────────┘
          optional: integrations/agent_sync.py ⇄ procurement-agent (Neon)
```

---

## Part 1: Outreach app (`outreach/`)

### Design principles

- **The Excel workbook is the only source of truth.** There is no app database. Every request reads `outreach-master.xlsx`, and every change is written back to it. Users can still edit the file in Excel; the dashboard picks up their edits on refresh or when the tab regains focus.
- **One search at a time.** A search is a record in the database, run in short steps by the open dashboard page (each step holds a lease), so it fits Vercel's time limits and two searches never run at once.
- **Sending is manual.** The app composes emails and records sends; it never sends email itself.
- **₹0.** Discovery uses Claude Code on the existing Claude plan (`ANTHROPIC_API_KEY` is removed from its environment, so it can't bill the API). The crawl is plain HTTP and MX checks are DNS lookups.

### Code layout

| Path | Role |
|---|---|
| [outreach/\_\_main\_\_.py](outreach/__main__.py) | Command line: `serve` (default), `search`, `status`. Logging goes to `data/logs/app.log`. If the app is already running, it just opens the browser. |
| [outreach/paths.py](outreach/paths.py) | Where the code, data folder (`data-location.txt`), backups and logs are. |
| [outreach/workbook.py](outreach/workbook.py) | `MasterWorkbook.edit()`: one lock, backup before saving (newest 30 kept), atomic swap, retry if the file changed on disk, and `WorkbookLocked` (HTTP 423) while Excel holds the file. Also the schema upgrade (`Added on` and `Lead source` columns, ranges extended to row 5000) and `append_leads`. |
| [outreach/leads.py](outreach/leads.py) | Lead rules: statuses, the 3-step sequence, follow-up dates, editable fields, and guard rails. |
| [outreach/search_jobs.py](outreach/search_jobs.py) | The Find leads search: emails for companies on file, new companies (crawler directories or a pasted Claude answer), checks, crawl, score, add. Runs in short steps driven by the dashboard page; no schedule. |
| [outreach/storage.py](outreach/storage.py) | Records online (Neon) or in local files; the workbook saved with a version check and backups. |
| [outreach/crawler/](outreach/crawler/) | `pipeline.py` (one search, step by step), `discover.py` (headless Claude), `crawl.py` (site crawler), `match.py` (product matching), `rules.py` (email choice and scoring), `leadrun.py` (bridge to `tools/lead_run`), `settings.json`. |
| [outreach/web/server.py](outreach/web/server.py), [outreach/web/static/](outreach/web/static/) | JSON API and the dashboard page (plain HTML, CSS and JavaScript; no build step). |
| [outreach/integrations/agent_sync.py](outreach/integrations/agent_sync.py) | Optional procurement-agent push and pull. It is on only when `agent-sync.json` exists (beside the data folder). |
| [tests/](tests/) | `python -m unittest discover -s tests -t .`: email rules, parsing, product matching, lead rules, workbook writes and the scheduler. |
| [scripts/install-autostart.ps1](scripts/install-autostart.ps1), [start-dashboard.bat](start-dashboard.bat) | Start at sign-in, or start by hand. |

### Workbook layout

Sheets: `Dashboard`, `Mailing List`, `Products`, `How to use`, `Activity` (one row per action) and `Contacts` (created by an agent pull).

`Mailing List` columns:

- **Research (read-only in the app):** ID (`SA-001`…), Segment (product group), Company, Website, Country, Region, City, Industry, Employees, Buyer type, Fit (1-5), Email type, Mail server check, Other emails found, Email found on, Phone, OK to cold email, Channel, Email rule (country), Next action, **Recommended products** (the target products), Product link 1/2, Pitch notes, Company description, **Added on**, **Lead source**.
- **Tracking (editable, `EDITABLE` in `leads.py`):** Primary email, Send status, Sequence step, First sent, Last sent, Replied?, Reply date, Outcome, Owner, Notes, OK to cold email.
- **Computed:** `Next follow-up` is Last sent + 4 days, while the status starts with "Sent", there has been no reply, and the step is below 3. Consent-request leads never get a follow-up.

### Lead lifecycle and guard rails

```
Not sent ─▶ Sent - step 1 ─▶ Sent - follow-up 1 ─▶ Sent - follow-up 2
                  └──────── Replied - interested / not now / not interested · Bounced · Unsubscribed · Do not email
```

**Mark sent** is refused for:
- leads with no email;
- leads with `OK to cold email = No` (Germany, Canada);
- suppressed statuses (Bounced, Unsubscribed, Do not email, Replied - not interested);
- a second email to a POPIA consent-request lead before they reply yes.

The research columns can't be edited from the app.

### Dashboard views

Only companies **with an email** are listed; those without one stay in the workbook and are handed to the email finder (Part 4). Every list is paginated (25, 50 or 100 rows per page, remembered per browser; Activity is paged by the server).

**Today's leads** (added today, or an older company whose email was found today, with their target products), **Ready to send**, **Follow-ups due**, **In sequence**, **Replies**, **All leads**, **Searches** (next and last search, history, product groups on or off), **Activity**. Each row has **Compose** (the email for the step, with the company's products, tracked link, country line, signature, address and unsubscribe line) and **✓ Sent** (with Undo).

### Local API (`outreach/web/server.py`)

| Method & path | Purpose |
|---|---|
| `GET /api/health` | App id and version. |
| `GET /api/data` | All leads, columns, dropdown options. |
| `GET /api/activity` | Newest 300 Activity rows. |
| `GET /api/search`, `GET /api/search/history` | Search status (progress, last result, next run, product groups) and past searches. |
| `POST /api/update` `{id, changes, label}` | Edit tracking fields. |
| `POST /api/action` `{id, action, owner?}` | `sent`, `replied-interested`, `replied-not-now`, `replied-not-interested`, `bounced`, `unsubscribed`, `queued`, `reset`. |
| `POST /api/search/run` | Start a search now (409 if one is running). |
| `POST /api/agent/push`, `POST /api/agent/pull` | Optional agent sync. |

**Security:**
- The server binds to `127.0.0.1` only.
- Requests are refused unless both `Host` and `Origin` are localhost. This blocks CSRF and DNS rebinding.
- Static files are served only from `outreach/web/static/`.

---

## Part 2: Procurement contact agent (`procurement-agent/`)

### Stack

Next.js 16 (App Router, TypeScript) · React 19 · Vercel Workflow (`workflow`) for durable jobs · Neon serverless Postgres · `exceljs` · `zod` · `jose` sessions · `@anthropic-ai/sdk` (claude mode only).

### What it does

1. Companies are imported by uploading the workbook or CSV in the agent's web UI, or pushed from the local dashboard.
2. A signed-in user starts a **job** with scope `missing`, `selected` or `all`. Only one job can run at a time.
3. `workflows/enrich.ts` runs one durable, retried step per company, `COMPANY_CONCURRENCY` companies at a time.
4. For each company, `lib/jobs.ts → processCompany` runs one of two engines, chosen by `ENRICH_MODE`:
   - **`rules`** (current setting, no AI): [lib/rules-agent.ts](procurement-agent/lib/rules-agent.ts). Apollo people search (free) → reveal emails of the best-ranked people → Prospeo → Hunter domain search.
   - **`claude`**: [lib/agent.ts](procurement-agent/lib/agent.ts). A Claude tool-use agent chooses whom to look up and can read company websites through the Firecrawl MCP server.
5. Every candidate goes through `saveContacts` ([lib/contacts-store.ts](procurement-agent/lib/contacts-store.ts)), which enforces the guards below.
6. The local dashboard pulls the results through `GET /api/sync/contacts`, or a user downloads an Excel export.

### Who it looks for ([lib/business.ts](procurement-agent/lib/business.ts), [lib/roles.ts](procurement-agent/lib/roles.ts))

- **Tier 1:** procurement, purchasing, sourcing, buyer and supply-chain managers.
- **Tier 2:** R&D, formulation, product development, quality and regulatory leads.
- **Tier 3:** owner, founder, CEO, MD or GM at small firms (under about 200 staff).
- **Tier 9:** other. Sales, marketing, HR and IT are not useful.

### Guards enforced in code

- **Sources:** only emails that a provider returned, or that appeared on the company's own site, during this run. No guessed addresses, no LinkedIn scraping.
- **Company domain:** the address must be on the company's domain. Webmail and other domains are rejected.
- **Verification:** addresses are checked with Hunter. Invalid and disposable addresses are dropped.
- **Spend caps:** `MAX_REVEALS_PER_COMPANY` and `MAX_CREDITS_PER_JOB`. Every paid call is logged in `credit_ledger`.
- **Cache:** provider responses are cached for 90 days, so retries never pay twice.
- **Suppression list:** sha256 hashes of opted-out emails and domains. It is permanent and survives contact deletion.
- **Country rules** ([lib/compliance.ts](procurement-agent/lib/compliance.ts)): Germany and Canada get `email_allowed = false`. UK, EU, US and South Africa each get a compliance note. This is general guidance, not legal advice.

### Database ([db/schema.sql](procurement-agent/db/schema.sql))

`companies` · `contacts` (unique per company + email) · `jobs` · `job_items` · `credit_ledger` · `provider_cache` · `suppression` · `audit_log`. Run `npm run db:migrate`; the schema is idempotent.

### API routes (`app/api/`)

| Route | Auth | Purpose |
|---|---|---|
| `auth/login`, `auth/logout` | none / session | Cookie session (`AUTH_USERS` holds scrypt password hashes). |
| `status` | session | Shows which providers and which mode are configured. |
| `companies` | session | List and import companies. |
| `jobs`, `jobs/[id]` | session | Start, list, check progress on or cancel enrichment jobs. |
| `contacts`, `contacts/[id]` | session | List contacts; suppress or delete one (erasure). |
| `export` | session | Download contacts as Excel. |
| `sync/companies`, `sync/contacts` | Bearer `SYNC_API_TOKEN` | Used by the local dashboard. |

### Key code locations

| To change… | Edit |
|---|---|
| Who the agent targets | `lib/business.ts`, `lib/roles.ts` |
| Provider calls | `lib/providers/{apollo,prospeo,hunter}.ts` |
| Credit costs, cache, budget | `lib/credits.ts` |
| Save gate and verification | `lib/contacts-store.ts` |
| Job orchestration and retries | `lib/jobs.ts`, `workflows/enrich.ts` |
| Environment variables and modes | `lib/env.ts`, `.env.example` |
| Agent UI | `app/dashboard.tsx`, `app/login/page.tsx` |

### Running it locally

```
cd procurement-agent
cp .env.example .env.local     # DATABASE_URL, SESSION_SECRET, AUTH_USERS, SYNC_API_TOKEN, provider keys
npm install
npm run db:migrate
npm run dev                    # http://localhost:3000
```

`agent-sync.json` (in `C:\Users\Vidha\SheetalOutreachData`) currently points at `http://localhost:3000`, so Push and Pull talk to a locally running agent. To use the deployed agent, change the URL to the Vercel deployment.

---

## Sync contract between the two parts

**Push** (`agent_sync.push`): Mailing List columns are mapped to agent fields as follows: `ID→id`, `Company→name`, `Website→website`, `Country`, `Segment`, `Industry`, `Company description→description`, `Fit (1-5)→fit`, `Employees`. Rows without a website are skipped.

**Pull** (`agent_sync.apply_pull`) does four things:

1. Rebuilds the `Contacts` sheet from scratch (15 columns, keyed by `Company ID` = Mailing List `ID`).
2. If a lead's Primary email is on the agent's suppression list, sets its status to **Unsubscribed**.
3. If the Primary email is empty, fills it with the best contact. Contacts are ranked by allowed to email first, then role tier, then verified.
4. **Upgrades** a generic `info@`-style Primary email to a named Tier 1 or Tier 2 contact, but only when the lead is still `Not sent` and the contact is `valid` or `accept_all`. The old address moves to "Other emails found".

Each change is logged in `Activity`. The lead drawer in the UI shows that company's agent contacts.

---

## Part 3: Lead research (`/lead-run`, free)

A Claude Code command that finds new buyer leads for one product cluster at a time and writes them to a review file. It uses only free sources and never sends emails, writes to the master workbook or runs automatically. Run it by hand, for example `/lead-run aromatic-chemicals USA UAE`.

| Path | Role |
|---|---|
| [.claude/commands/lead-run.md](.claude/commands/lead-run.md) | The command: rules, steps, research brief, lead JSON schema. |
| [tools/lead_run/clusters.json](tools/lead_run/clusters.json) | Product clusters (C01–C08), run order, proposed HS codes (HS_UNVERIFIED), and checks to clear before a run. |
| [tools/lead_run/countries.json](tools/lead_run/countries.json) | Country email rules. Germany, Canada and sanctioned countries are blocked; EU/UK leads are flagged. |
| [tools/lead_run/comtrade.py](tools/lead_run/comtrade.py) | Ranks importing countries for a cluster (free UN Comtrade API). |
| [tools/lead_run/finalize.py](tools/lead_run/finalize.py) | Validates, dedupes, MX-checks, screens sanctions lists, checks opening lines, scores, and writes `data/leads-<cluster>-<date>.xlsx`. |
| [tools/lead_run/spotcheck.py](tools/lead_run/spotcheck.py) | Re-opens a sample of sources to confirm what each lead claims. |

Run data stays in git-ignored `data/`: `data/runs/*.json` (research), `data/runs/run-log.csv` (what ran where), and `data/cache/` (sanctions lists).

### `/sellbird-leads`: the same review file, with SellBird finding companies and people

[SellBird](https://github.com/ethanplusai/sellbird) (AGPL-3.0) is an open-source outreach platform. It sits in `tools/sellbird` as a git submodule pinned to a reviewed version (`git submodule update --init` after cloning). Two of its parts are used: its free web-search providers (TinyFish, Serper: a free key in `.env`) to list candidate companies, and its people reader (`collectors/people.py`), which reads names and job titles off a company's own pages. Its sending, address guessing, paid sources and setup are never run, and it is not deployed (`.vercelignore`).

```
candidates (SellBird search, or Claude web search) ─▶ enrich: app crawler + SellBird people reader + product match
    ─▶ draft leads ─▶ review (buyer? right person? scores, opening line) ─▶ finalize.py ─▶ spotcheck.py ─▶ data/leads-*.xlsx
```

| Path | Role |
|---|---|
| [.claude/commands/sellbird-leads.md](.claude/commands/sellbird-leads.md) | The command: `/sellbird-leads <cluster> <market…>`, `contacts <run.json>`, `setup`. All `/lead-run` rules apply. |
| [tools/sellbird_bridge/sellbird_leads.py](tools/sellbird_bridge/sellbird_leads.py) | `providers`, `discover`, `enrich`, `contacts`. Picks the contact buyer first (purchasing, then R&D/technical, then owner/MD); uses only published emails. |
| [tests/test_sellbird_bridge.py](tests/test_sellbird_bridge.py) | Contact and email choice, search phrases (offline; skipped without the submodule). |

---

## Part 4: Daily lead search (inside the app, `outreach/crawler/`)

It runs when someone clicks **Find leads** (there is no schedule). On Vercel and on the PC it runs in short steps from the open page ([search_jobs.py](outreach/search_jobs.py)); `python -m outreach search` still runs the older one-go pipeline on the PC (headless Claude Code for discovery). Each search produces up to 20 leads with a published email: first by finding emails for companies already on file, then new export buyers as `Not sent` leads (`Lead source = Daily crawler`, `Added on = today`).

0. **Emails for companies on file (first priority, [emailfind.py](outreach/crawler/emailfind.py)):** companies with no email (and not blocked, suppressed or `OK to cold email = No`), best fit first, up to 30 per search, at most 3 tries a week apart:
   - their own website, crawled up to 12 pages;
   - if the site was readable but showed no email: one headless Claude web search for the page that publishes it, which the crawler then opens itself (the email counts only if it is really on the company's site);
   - if still nothing, or the site refuses bots: Hunter domain search (emails Hunter saw published, confidence 70+), inside the free plan: at most 25 searches a month, always leaving 10 credits for the procurement agent. The key is in `secrets.json` beside the data folder.

   A found email fills `Primary email`, `Email type`, `Email found on`, `Next action` and `Email added = today`, and is logged in Activity. Each one counts toward the 20; the new-company search below only fills the rest (and is skipped, without moving the rotation, when the target is met). Attempts are in `data/runs/email-finder.json`.
1. **Pick:** the next enabled product group (rotation) and the 2 markets that group has covered least (`run-log.csv`).
2. **Discover:** headless Claude Code (`claude -p`, WebSearch and WebFetch only) proposes about 18 buyer companies per market, with both markets in parallel. If an answer came from memory without searching, it retries once.
3. **Pre-check:** it drops blocked countries and blocked country domains (`.de`, `.ca`, sanctioned countries), companies already on file, marketplaces and directories, and OFAC/UN sanctions matches.
4. **Crawl:** each company's own site, lightly:
   - honest User-Agent;
   - at most 8 pages and 60 seconds per site, with 1.5 seconds between requests;
   - never logs in or submits forms.

   robots.txt is ignored by default; set `crawl.respect_robots` to turn it back on. A site that answers 403, 429 or 503 is left alone, never retried with a disguised identity.
5. **Qualify:** an email is used only if:
   - it was seen on the company's site and is on the company's domain;
   - it is not free-mail and not an HR, privacy or no-reply inbox;
   - its domain has MX.

   Buying inboxes rank first, then named people, then general inboxes, then sales inboxes.
6. **Score and add:** site text is matched to the group's products by name, alias or CAS number, using the same 100-point score as `/lead-run`. The leads scoring 50 or more are added, best first, each with recommended products, tracked links and a claim-checked pitch line.

**Settings** ([outreach/crawler/settings.json](outreach/crawler/settings.json), read fresh for every search):
- `daily_target`
- `email_finder`: tries per company, retry gap, web search, Hunter monthly cap and reserve
- `min_score`
- `markets`
- `clusters.*.enabled`: a group stays off until its `before_running` checks in `clusters.json` are cleared
- excluded products
- crawl limits

**Records:**
- Each search writes `data/runs/daily-<date>-<cluster>.json`, listing every candidate with its outcome.
- It appends a row to `data/runs/run-log.csv`.
- It updates `data/runs/daily-state.json`, which holds the rotation and the last result.
- If Excel has the workbook open, the leads are parked in `daily-pending.json` and added on the next search.

---

## Data privacy

- **Data location:** contact data (the master workbook, run files, logs) and backups live in `C:\Users\Vidha\SheetalOutreachData\data` and `...\backups`, outside OneDrive, so they stay on this PC. `data-location.txt` in the project root holds that path; the dashboard, `/lead-run` tools and the daily crawler all read it (set `OUTREACH_DATA` to override, delete the file to fall back to `./data`). Wherever this page says `data/`, it means that folder.

- **Secrets:** `secrets.json` (Hunter key) and `agent-sync.json` live in `C:\Users\Vidha\SheetalOutreachData`, outside OneDrive and git. `procurement-agent/.env.local` must stay in its folder for Next.js; it is git-ignored.
- `data/`, `backups/`, `*.xlsx`, `agent-sync.json` and `procurement-agent/.env*` are git-ignored because they hold third-party contact data or secrets. Keep it that way.
- Push only the `procurement-agent/` folder to a repository or to Vercel, never the parent folder.
- Before every commit, check `git status` to make sure none of the files above are staged.
