# Project overview: Sheetal Aromatics outreach system

This page explains how the project fits together: what each part does, how data moves between the parts, and where to make changes. For day-to-day usage steps, see [README.md](README.md). For deploying the agent, see [procurement-agent/README.md](procurement-agent/README.md).

## What the project is for

Sheetal Aromatics (Ahmedabad, India, est. 2005) supplies and exports raw materials: aromatic chemicals, pharma intermediates, essential oils, botanical powders and food and pharma ingredients. This project supports cold-email outreach to B2B buyers (manufacturers, formulators, distributors and importers) and has two parts:

1. **Outreach dashboard** (this folder): a local web app over one Excel workbook. Team members (owners: Shailesh, Vidhan) use it to pick leads, compose emails, record sends, replies and outcomes, and keep follow-ups on schedule.
2. **Procurement contact agent** (`procurement-agent/`): a separate Next.js app deployed on Vercel. For each target company it finds the people who buy or specify raw materials and verifies their work emails. The dashboard pushes companies to the agent and pulls the contacts back into the workbook.

```
┌──────────────────────────── Local PC ────────────────────────────┐        ┌───────────── Vercel ─────────────┐
│                                                                  │        │                                  │
│  Browser UI (static/)  ⇄  server.py (127.0.0.1:8765)             │ push   │  procurement-agent (Next.js 16)  │
│                              │        │                          │ ─────▶ │   /api/sync/companies            │
│                              │        └─ agent_sync.py ──────────┼────────┤   /api/sync/contacts             │
│                              ▼                                   │ ◀───── │                                  │
│                data/outreach-master.xlsx                         │ pull   │  Vercel Workflow: 1 step/company │
│       (Mailing List, Activity, Contacts, Products, ...)          │        │  Apollo → Prospeo → Hunter       │
│                backups/ (last 30 copies)                         │        │  (optional Claude + Firecrawl)   │
└──────────────────────────────────────────────────────────────────┘        │  Neon Postgres                   │
                                                                            └──────────────────────────────────┘
```

---

## Part 1: Outreach dashboard (local)

### Design principle

**The Excel workbook is the only source of truth.** The server has no database. Every request re-reads `data/outreach-master.xlsx`, and every UI change is written straight back to it. Users can still edit the file in Excel; the UI picks up those edits on refresh or when the browser tab regains focus.

### Files

| Path | Role |
|---|---|
| [server.py](server.py) | HTTP server on the Python standard library (`ThreadingHTTPServer`) plus `openpyxl`. Reads and writes the workbook, serves `static/`, exposes a small JSON API. |
| [agent_sync.py](agent_sync.py) | Client for the Vercel agent: pushes companies, pulls contacts, writes the `Contacts` sheet, fills or upgrades Primary emails and applies suppressions. |
| [static/index.html](static/index.html), [static/app.js](static/app.js), [static/styles.css](static/styles.css) | Plain HTML, CSS and JavaScript UI with no build step: tabs, filters, KPI tiles, lead drawer, compose dialog and activity log. |
| [start-dashboard.bat](start-dashboard.bat) | Windows double-click launcher (`python server.py`). |
| `data/outreach-master.xlsx` | The master workbook. Git-ignored. |
| `backups/` | A timestamped copy is made before every save; the newest 30 are kept. Git-ignored. |
| `agent-sync.json` | Agent URL and sync token. Private and git-ignored. Its presence turns on the Push and Pull buttons. |

### Workbook layout

Sheets: `Dashboard`, `Mailing List` (about 175 leads), `Products`, `How to use`, `Activity` (created on first write) and `Contacts` (created by the first agent pull).

`Mailing List` columns fall into three groups:

- **Research (read-only in the UI):** ID (e.g. `SA-001`), Segment, Company, Website, Country, Region, City, State / region, Industry, Employees, Buyer type, Fit (1-5), Email type, Mail server check, Other emails found, Email found on, Website check, Phone, LinkedIn, Channel, Email rule (country), Next action, Recommended products, Product link 1/2, Pitch notes, Apollo account ID, Company description, Next follow-up (an Excel formula).
- **Tracking (editable in the UI, the `EDITABLE` set in `server.py`):** Primary email, Send status, Sequence step, First sent, Last sent, Replied?, Reply date, Outcome, Owner, Notes, OK to cold email.
- **Computed by the server:** `Next follow-up` is recomputed by the same rule as the Excel formula: Last sent + 4 days, while the status starts with "Sent", there has been no reply and the step is below 3.

### Lead lifecycle

```
Not sent ─▶ (Queued) ─▶ Sent - step 1 ─▶ Sent - follow-up 1 ─▶ Sent - follow-up 2
                              │                  │                     │
                              └────── Replied - interested / not now / not interested
                                       Bounced · Unsubscribed · Do not email
```

- **Mark as sent** increments `Sequence step` (capped at 3), sets `Send status`, `Last sent`, `First sent` (first send only) and `Owner`.
- **Suppressed statuses:** `Bounced`, `Unsubscribed`, `Do not email` and `Replied - not interested`. The server refuses to mark these leads as sent.
- **Country rule:** leads with `OK to cold email = No` (Germany and Canada) also can't be marked as sent. They appear under the **LinkedIn / phone** tab instead.
- **Outcome** values track the sales pipeline: Sample requested, Specs/COA sent, Quoted, Trial order, Regular buyer, Lost - price, Lost - other, Not a fit.
- Every write appends a row to the `Activity` sheet: timestamp, ID, company, action and details.

### UI views (tabs in `app.js` → `VIEWS`)

Ready to email · Follow-ups due · In sequence · Replies · Needs research (no email yet) · LinkedIn / phone · All leads · Activity log.

**Compose** builds the email in the browser from `template()` in `app.js`. It picks one of three sequence steps, or a consent-request variant when `Channel = "Email (consent request)"`. The email includes recommended products, the tracked product link, a country-specific line (US test reports, Halal for Gulf/SE Asia), a source line for European leads, the sender's signature, the postal address and an unsubscribe line. Sending happens in the user's own mail app (`mailto:` or copy and paste). The dashboard does **not** send email itself.

### Local API (`server.py`)

| Method & path | Purpose |
|---|---|
| `GET /api/data` | All leads plus columns, dropdown options, file modified time and whether agent sync is configured. |
| `GET /api/activity` | The newest 300 Activity rows. |
| `POST /api/update` | `{id, changes, label}`: edit editable fields for one lead. |
| `POST /api/action` | `{id, action}` where action ∈ `sent`, `replied-interested`, `replied-not-now`, `replied-not-interested`, `bounced`, `unsubscribed`, `queued`, `reset`. |
| `POST /api/agent/push` | Send Mailing List companies (those with a website) to the agent. |
| `POST /api/agent/pull` | Fetch the agent's contacts and write them into the workbook. |

### Safety and robustness

- Binds to `127.0.0.1` only. POST requests from any origin other than localhost are rejected (CSRF guard).
- One global lock serialises writes. Saves go to a temporary file, then a backup is made, then `os.replace` swaps the file in.
- If Excel has the file open, the save hits a `PermissionError` and the API returns **423** with a "close it in Excel" message.
- Static file serving is confined to `static/` (path-traversal check).

### Running it

```
python server.py               # opens http://localhost:8765
python server.py --no-browser
```

| Environment variable | Default | Use |
|---|---|---|
| `OUTREACH_XLSX` | `data/outreach-master.xlsx` | Point at a test workbook. Its backups then go next to that file. |
| `PORT` | `8765` | Server port. |
| `AGENT_URL`, `AGENT_TOKEN` | from `agent-sync.json` | Agent connection. |

Requires Python 3 and `openpyxl`.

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

The local `agent-sync.json` currently points at `http://localhost:3000`, so Push and Pull talk to a locally running agent. To use the deployed agent, change the URL to the Vercel deployment.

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

## Data privacy

- `data/`, `backups/`, `*.xlsx`, `agent-sync.json` and `procurement-agent/.env*` are git-ignored because they hold third-party contact data or secrets. Keep it that way.
- Push only the `procurement-agent/` folder to a repository or to Vercel, never the parent folder.
- The folder is not a git repository yet. If you initialise one, check `git status` before the first commit to make sure none of the files above are staged.
