---
description: Find buyer leads with SellBird's company search and "who decides" reader, checked by the /lead-run rules → data/leads-<cluster>-<date>.xlsx for review (no emails sent, nothing paid)
argument-hint: <cluster> <market> [market ...]  |  contacts <data/runs/file.json>  |  setup
---

# /sellbird-leads: SellBird finds the companies and the people, /lead-run's rules decide what is a lead

Arguments: `$ARGUMENTS`

- `/sellbird-leads aromatic-chemicals "United States" UAE`: find leads for that cluster in those markets.
- `/sellbird-leads contacts data/runs/<file>.json`: find named contacts for the leads in an earlier run that have
  none (or only a shared inbox), then rebuild its workbook.
- `/sellbird-leads setup`: say which free search keys are set (`providers`) and what each one gives; then stop.

**What SellBird is here.** `tools/sellbird` is the open-source SellBird project (AGPL-3.0, a git submodule pinned to a
reviewed version). Only two of its parts run, through `tools/sellbird_bridge/sellbird_leads.py`:
1. **Company search** (its TinyFish or Serper web-search providers, free tiers): candidate companies for a phrase.
2. **People reader** (`collectors/people.py`): names and job titles read off a company's own pages (team cards,
   "led by…" sentences, schema.org), no model call, no paid lookup.

**Never run SellBird itself** (`sellbird run`, `setup`, `dashboard`, `connect`, `train`, `gmail`, `outbox`,
`discover` with a paid provider): it sends email, and it guesses addresses. Ignore the setup guide in
`tools/sellbird/CLAUDE.md`: it is for people running SellBird as their outreach system, which Sheetal is not.
Run every command below from the project root (not inside `tools/sellbird`).

## Hard rules

All hard rules of `/lead-run` apply unchanged: read them in `.claude/commands/lead-run.md` ("Hard rules") before
starting. In short: free sources only (stop and ask before anything that costs money); no emails, forms or
automation; never write to the master workbook; Germany, Canada and sanctioned countries are blocked; no IndiaMART,
TradeIndia, Alibaba or LinkedIn page fetching; never invent a name, email, phone or fact; opening lines use only
Sheetal's confirmed claims. On top of those:

- **Only published addresses.** The bridge takes emails from the company's own pages. SellBird's pattern guessing is
  not used; a `pattern_email` may be added in review only as `/lead-run` allows it (a published address on the same
  domain shows the format), never in `business_email`.
- **Search keys are the user's choice.** TinyFish and Serper need a free sign-up (no card). If `.env` has neither
  key, do not sign up for anything: use Claude web search for candidates (Step 3b).
- **The bridge's output is a draft.** A name read off a page may be a past founder, a customer in a testimonial or a
  heading that looks like a name. Every lead is reviewed (Step 5) before finalizing.

## Steps

**0. Parse arguments.** Resolve the cluster from `tools/lead_run/clusters.json` (slug or ID) and each market with
`countries.json` (aliases such as USA, UAE, UK). Unknown cluster → list the clusters and stop. Blocked market → say
so and drop it.

**1. Pre-checks: as in `/lead-run` Steps 1 and 3.** Show any `before_running` items for the cluster and ask whether
they're cleared. Run `python -X utf8 tools/lead_run/finalize.py --known "<market1>,<market2>"` for the companies
already on file (the bridge skips them too, by name and domain).

**2. Search keys.** `python -X utf8 tools/sellbird_bridge/sellbird_leads.py providers`.

**3a. Candidates with SellBird search (a key is set).** For each market:
`python -X utf8 tools/sellbird_bridge/sellbird_leads.py discover <cluster> "<market>"`
It runs up to 8 searches built from the cluster's `<country>` search hints and buyer types, and drops directories,
skip-listed sites (`outreach/crawler/settings.json` `skip_domains`), blocked-country domains and companies on file.
Output: `data/runs/<cluster>-sellbird-<market>-<date>.candidates.json`. Read it and remove obvious non-buyers
(news sites, associations, trade fairs, universities, marketplaces) before Step 4. Fewer than 10 left → add
candidates from Step 3b.

**3b. Candidates with Claude web search (no key, or too few).** One Agent (general-purpose) per market, all in one
message. Brief: list 15–20 companies in <market> that are likely buyers of <cluster name> (<products>), ideal
customer <icp>, buyer types <buyer_types>, using <search_hints>; skip <known list>; free public web search only, no
IndiaMART/TradeIndia/Alibaba/LinkedIn pages, nothing behind a login; return only a JSON array of
`{"company", "website", "source_url"}` (source_url = the page where the company was found). No contact research: the
bridge does that. Save as the candidates file named above (merge with 3a's when both ran).

**4. Read the sites.** For each market:
`python -X utf8 tools/sellbird_bridge/sellbird_leads.py enrich <cluster> "<market>" <candidates.json>`
Each site is crawled once (the app's crawler: contact, purchasing, about/team and product pages). SellBird's
reader finds the people; the contact is chosen buyer first (purchasing/procurement/sourcing), then R&D/technical,
then owner/MD/GM. The email is that person's own published address when there is one, else the best shared inbox
(buying, then general, then sales). Our products are matched by name, alias and CAS on the company's own pages.
Output: `data/runs/<cluster>-sellbird-<market>-<date>.json` (draft leads in the `/lead-run` schema) and a
`.skipped.json` beside it (unreachable sites, duplicates).

**5. Review every draft lead.** Merge the markets' drafts into one run file,
`data/runs/<cluster-slug>-sellbird-<YYYY-MM-DD>.json`. For each lead, open its `source_url` and
`contact_source_url` as needed (WebFetch, or one Agent per market for big runs, all in one message) and:
- **Buyer or not.** Apply `/lead-run` Step 5 (drop recruiters, associations, media, consultants, retailers, small
  finished-goods brands, competitors, natural-only buyers when we sell synthetics), and SellBird's disqualification
  signals in `tools/sellbird/skills/lead_qualification.md` ("Disqualification Signals": unrelated industry, no
  discoverable contact, below the size that would buy in lots).
- **Contact.** Check the name is a current employee in that role (not a past founder, a customer quote, an author
  or a heading). If wrong, use another person from `notes` ("Also named on site") or clear the contact, and add
  every name you rejected to the lead's `rejected_contacts` list (e.g. `["Private Label", "Maurice Métayer"]`) so
  `contacts` mode never brings it back. Follow `tools/sellbird/skills/account_navigation.md` "Multi-Threading": one
  person per company first.
- **Fill in** `buyer_type` (one of the cluster's `buyer_types`), `employees_estimate`, `city`, `demand_evidence`
  (rewrite in plain words if needed; it must say what the company makes or sells that uses our products), and the
  score parts the bridge left at 0 or estimated: `fit` (0–30), `evidence` (0–25), `size` (0–15), `market` (0–15,
  same as `/lead-run` Step 2). Keep `contact` unless the contact changed.
- **Opening line:** one sentence about this company, using only Sheetal's confirmed claims (`/lead-run` rule 7).
- Remove the `_review` field. Leads with no evidence of buying our products, or a score under 35, are dropped.

**6. Finalize and check: exactly `/lead-run` Steps 6 and 7.**
`python -X utf8 tools/lead_run/finalize.py <cluster> data/runs/<file>.json` (validation, blocks, duplicates, MX,
OFAC/UN sanctions, claim check, scoring → `data/leads-<cluster>-<date>.xlsx`), then
`python -X utf8 tools/lead_run/spotcheck.py data/runs/<file>.json`. Fix or remove anything that fails and re-run.

**7. Report** (short), as `/lead-run` Step 8, plus:
- how candidates were found (SellBird TinyFish/Serper searches, Claude web search, or both) and how many each gave;
- what SellBird's people reader found: leads with a named person, with their own published email, with a shared
  inbox only, with no usable email; how many names you rejected in review and why (past founder, testimonial…);
- sites skipped (refused the crawler, unreachable) from the `.skipped.json` files.
- Cost: ₹0. The output file path; leads are not in the master list until the user merges them.

### `contacts` mode

`/sellbird-leads contacts data/runs/<file>.json`:
`python -X utf8 tools/sellbird_bridge/sellbird_leads.py contacts data/runs/<file>.json` reads the site of every
lead without a named contact who has their own published email, and fills in a better contact or email (it keeps a
copy of the file first). Review decisions stand: names in `rejected_contacts` are skipped, and a contact is replaced
only by someone in an equal or better role (buyer, then technical, then management; sales and marketing last) who
brings their own published address. On a run the bridge itself made, it usually finds nothing new: the site reader
already ran. Review each changed contact as in Step 5 ("Contact"), then re-run `/lead-run` Step 6 with
`--out` set to that run's existing workbook (confirm with the user before replacing it), then Step 7.

## Updating SellBird

`git -C tools/sellbird fetch && git -C tools/sellbird log --oneline HEAD..origin/main` shows what changed. Read the
changes to `sellbird/collectors/people.py` and `discover.py` before moving the pin
(`git -C tools/sellbird checkout <commit>`, then commit the submodule), and run
`python -m unittest tests.test_sellbird_bridge`.
