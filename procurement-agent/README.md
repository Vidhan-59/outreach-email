# Procurement Contact Agent

Finds the people who **buy or specify raw materials** at your target companies: procurement and purchasing heads, sourcing managers, R&D/formulation leads, and owners at small firms. It gets their work emails, verifies them, and stores them for your outreach Excel file. Built for Sheetal Aromatics and deployed on Vercel.

## Two engines

| `ENRICH_MODE` | What runs | Needs |
|---|---|---|
| `rules` (current setting) | A fixed pipeline with no AI model: Apollo search, then reveals for the best-ranked buyers, then Prospeo, then Hunter. Costs only provider credits. | No Anthropic key |
| `claude` | A Claude agent decides who to look up. It can also read company websites through the Firecrawl MCP server. | `ANTHROPIC_API_KEY` |
| `auto` | `claude` if `ANTHROPIC_API_KEY` is set, otherwise `rules`. | |

Both engines use the same guards, caps, cache and verification described below.

## How it works (claude mode)

```
Local outreach dashboard ──push companies──▶  Agent on Vercel  ──contacts──▶  Excel (Contacts sheet)
                                               │
                    Vercel Workflow: one durable, retried step per company
                                               │
          Claude agent (tool runner) decides who to look up, then calls:
           • Apollo  – free people search by company domain + titles, then email reveal
           • Prospeo – fallback search + verified-email reveal
           • Hunter  – domain search, email finder, mailbox verification
           • Firecrawl remote MCP server (via Claude's MCP connector) – reads the company's
             own team / about / contact pages
           • any extra remote MCP servers you add (EXTRA_MCP_SERVERS)
                                               │
                     Neon Postgres: companies, contacts, jobs, credit ledger, cache,
                     suppression list, audit log  →  Excel export
```

**Rules the code enforces.** These do not depend on the model following instructions:

| Guard | How |
|---|---|
| **No invented emails** | `save_contacts` accepts only addresses that a provider returned, or that appeared on the company's own website through an MCP tool, in this run. |
| **Company only** | Searches and reveals are pinned to the company's domain. An address at a different domain, or a webmail address, is rejected. |
| **Verified** | Before saving, every address without provider verification is checked with Hunter. Invalid and disposable mailboxes are dropped. |
| **Spend caps** | Paid reveals are capped per company (`MAX_REVEALS_PER_COMPANY`). Estimated credits are capped per job (`MAX_CREDITS_PER_JOB`). Every paid call is written to `credit_ledger`. |
| **No double spend** | Provider responses are cached for 90 days. Workflow retries and re-runs never pay twice for the same lookup. |
| **Do-not-contact** | Suppressed emails and domains (stored as sha256) are never collected again. Deleting a contact keeps the address suppressed. |
| **Country rules** | Germany and Canada contacts are stored with `OK to cold email = No`. Each contact carries a compliance note and its lawful basis. |
| **Excluded data** | No LinkedIn scraping, no guessed addresses, no phone numbers, no personal emails. |

## Deploy to Vercel (about 20 minutes)

Vercel's Hobby plan is for non-commercial use, so plan on **Pro** for a business tool. Pro also allows longer functions.

1. **Put the code on Vercel.** Do one of the following:
   - **Deploy with the CLI:** run `npm i -g vercel`, then run `vercel` inside this `procurement-agent` folder.
   - **Use a repository:** push **only this folder** to a private GitHub repo and import it in Vercel.
   - Do **not** push the parent `outreach-dashboard` folder. Its `data/` folder holds contact data.
2. **Add the database.** Either:
   - in Vercel, open **Storage → Marketplace → Neon (Postgres) → Create** and connect it to the project, which adds `DATABASE_URL`; or
   - in the Neon Console, create a project, click **Connect**, and copy the connection string into `DATABASE_URL`.
3. **Create the tables.** Copy `DATABASE_URL` into `.env.local` (`vercel env pull .env.local`), then run:
   ```
   npm install
   npm run db:migrate
   ```
4. **Set the environment variables** (Project → Settings → Environment Variables). See `.env.example`:
   - `ENRICH_MODE=rules`. Set `ANTHROPIC_API_KEY` only if you switch to `claude`.
   - `SESSION_SECRET`: 32 or more random characters.
   - `SYNC_API_TOKEN`: 32 or more random characters.
   - `AUTH_USERS`: run `npm run hash-password -- "your password"` for each user, then set `username:<hash>`. Separate several users with commas. A username can be a name (`sheetal aromatics`) or an email.
   - Provider keys: at least one of `APOLLO_API_KEY`, `PROSPEO_API_KEY` or `HUNTER_API_KEY`. `HUNTER_API_KEY` is also what verifies emails. `FIRECRAWL_API_KEY` is used only in claude mode.
5. **Redeploy:** run `vercel --prod`, or push again.
6. **Test with a small job.** Open the site, sign in, upload `outreach-master.xlsx`, tick **3 companies**, and click **Selected**. Check the results, the credits used and the Excel download before running everything.

### Provider notes

- **Apollo:** create the key under Settings → Integrations → API. The key needs access to **People API Search** and **People Enrichment**: use a master key, or tick those endpoints. Search is free; a revealed email costs 1 credit. Check that your plan includes API access.
- **Hunter:** the free plan gives 50 credits a month. A verification costs 0.5 credit, and a found email costs 1 credit.
- **Prospeo:** free API access with a small monthly allowance. Searches cost 1 credit per page, and reveals cost 1 credit.
- **Firecrawl:** connects to `https://mcp.firecrawl.dev/v2/mcp` with your key as a Bearer token. Allowed tools are set in `FIRECRAWL_TOOLS`.

### Claude model and cost (claude mode only)

In rules mode there is no model cost: you pay only provider credits.

The default is `claude-opus-5-5` at effort `medium`; change it with `CLAUDE_MODEL` and `CLAUDE_EFFORT`. At roughly 30K input and 3K output tokens per company, expect about **$0.15–0.20 per company on Opus 5.5**, or about half that on `claude-sonnet-5-5`, plus provider credits. Prompt caching cuts the repeated system prompt. Refusal fallbacks (`fallbacks: "default"`) are switched on for the models that support them.

## Connect your local outreach dashboard

Create `outreach-dashboard/agent-sync.json`. It is private and git-ignored:

```json
{ "url": "https://your-agent.vercel.app", "token": "the SYNC_API_TOKEN value" }
```

Restart the dashboard. Two new buttons appear:

- **⇪ Push companies:** sends the Mailing List to the agent.
- **⇩ Pull contacts:** writes the agent's contacts to a **Contacts** sheet in `outreach-master.xlsx`. It also:
  - fills empty Primary emails;
  - upgrades a generic `info@`-style Primary email to a named procurement or technical contact, but only before any email has been sent;
  - marks addresses suppressed in the agent as **Unsubscribed**;
  - logs everything in the Activity sheet.

## Run locally

```
cp .env.example .env.local   # fill in DATABASE_URL (Neon), keys, AUTH_USERS, SESSION_SECRET
npm install
npm run db:migrate
npm run dev                  # http://localhost:3000
```

Vercel Workflow runs locally in dev mode too. To inspect runs, use `npx workflow web`.

## Operations

- **Cancel a job:** click **Cancel job**. Companies already running finish; the rest are skipped.
- **Opt-outs:** **Suppress** marks the contact and adds the address to the permanent do-not-contact list.
- **Erasure request:** **Delete** removes the person's data and keeps the address suppressed.
- **Retention:** re-verify or delete contacts with no engagement after 12 months. The `collected_at` and `verified_at` columns support this.
- **Audit:** logins, imports, jobs, exports and suppressions are written to `audit_log`.
- **Changing what the agent looks for:** edit `lib/business.ts` (who you are and the role tiers) and `lib/roles.ts` (title matching).

## Project layout

| Path | Purpose |
|---|---|
| `lib/agent.ts` | Claude agent: tools, MCP connector, evidence registry, `save_contacts` guards |
| `lib/providers/*` | Apollo, Prospeo and Hunter REST clients |
| `lib/credits.ts` | 90-day response cache, credit ledger, job budget |
| `lib/jobs.ts`, `workflows/enrich.ts` | Durable batch with idempotent per-company steps |
| `lib/compliance.ts`, `lib/roles.ts` | Country rules, suppression, role tiers |
| `lib/companies.ts`, `lib/excel.ts` | Import from xlsx/csv; Excel export |
| `app/api/*` | Authenticated API, plus `/api/sync/*` for the local dashboard (Bearer token) |
| `db/schema.sql` | Postgres schema (`npm run db:migrate`) |

*Country email rules are general guidance, not legal advice.*
