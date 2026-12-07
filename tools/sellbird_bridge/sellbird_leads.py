"""SellBird's lead-finding parts, inside Sheetal's free lead tools.

SellBird (tools/sellbird, a git submodule: https://github.com/ethanplusai/sellbird, AGPL-3.0) is an outreach
platform built for local businesses. Two of its parts are useful here, and only those two are used:

  * its web-search providers (TinyFish, Serper: free tiers, a key in .env) to list candidate companies;
  * its "who decides" reader (collectors/people.py): names and job titles read off a company's own pages,
    with no model call and no paid lookup.

Everything else stays Sheetal's: the crawler and email ranking (outreach/crawler), product matching against the
Products tab, and the /lead-run rules (blocked countries, duplicates, sanctions, claims) in tools/lead_run.
SellBird's sending, its email-address guessing and its paid sources are never used: the output is a draft run
file for /sellbird-leads to review and then pass to tools/lead_run/finalize.py, which writes
data/leads-<cluster>-<date>.xlsx for a person to check. Nothing here writes to the master workbook.

    python -X utf8 tools/sellbird_bridge/sellbird_leads.py providers
    python -X utf8 tools/sellbird_bridge/sellbird_leads.py discover <cluster> <market> [--provider auto] [--max-queries 8]
    python -X utf8 tools/sellbird_bridge/sellbird_leads.py enrich <cluster> <market> <candidates.json>
    python -X utf8 tools/sellbird_bridge/sellbird_leads.py contacts <data/runs/run.json>
"""
from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import json
import os
import re
import shutil
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]                       # outreach-dashboard/
SELLBIRD = ROOT / "tools" / "sellbird"
for p in (ROOT / "tools" / "lead_run", ROOT):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from common import DATA, RUNS, cluster_products, country_info, domain, find_cluster, products  # noqa: E402

# Free providers only. SellBird's others (DataForSEO, Scavio) bill per search.
FREE_PROVIDERS = ("tinyfish", "serper")
KEY_NAMES = {"tinyfish": "TINYFISH_API_KEY", "serper": "SERPER_API_KEY"}

# Who to write to, best first: the buyer, then the technical side, then whoever runs the company.
# SellBird ranks owners first (it sells to small shops); a raw-materials supplier wants purchasing.
ROLE_TIERS = [
    re.compile(r"purchas|procure|sourcing|buyer|buying|supply chain|raw material|material", re.I),
    re.compile(r"r\s?&\s?d|research|technical|formulat|perfumer|flavou?rist|chemist|product develop|innovation|"
               r"quality|regulatory|laborator|scientist", re.I),
    re.compile(r"owner|founder|ceo|chief executive|managing director|\bmd\b|president|general manager|\bgm\b|"
               r"director|partner|proprietor|coo|operations", re.I),
]
SELLING_ROLE = re.compile(r"\bsales\b|marketing|business development|account (manager|executive)|customer service",
                          re.I)
TEMPLATE_KEY = re.compile(r"^(your|xxx|changeme|placeholder|<)", re.I)


# ── setup ──────────────────────────────────────────────────────────────────────────────────────────────────────

def load_sellbird():
    """Puts the submodule on the path. SellBird's own config and database are never touched; SELLBIRD_HOME points
    at the data folder anyway, so nothing it might write can land in the repo."""
    if not (SELLBIRD / "sellbird" / "__init__.py").exists():
        raise SystemExit("SellBird isn't checked out. Run:  git submodule update --init tools/sellbird")
    if sys.version_info < (3, 11):
        raise SystemExit("SellBird needs Python 3.11 or newer.")
    os.environ.setdefault("SELLBIRD_HOME", str(DATA / "sellbird"))
    if str(SELLBIRD) not in sys.path:
        sys.path.insert(0, str(SELLBIRD))


def provider_keys() -> dict:
    """SellBird-style env ({'tinyfish_api_key': ...}) from the environment or the project's .env. Values are never
    printed."""
    found = {}
    env_file = ROOT / ".env"
    file_vals = {}
    if env_file.exists():
        for line in env_file.read_text(encoding="utf-8", errors="replace").splitlines():
            m = re.match(r"\s*([A-Z_]+)\s*=\s*(.*?)\s*$", line)
            if m:
                file_vals[m.group(1)] = m.group(2).strip().strip('"').strip("'")
    for prov, name in KEY_NAMES.items():
        val = (os.environ.get(name) or file_vals.get(name) or "").strip()
        if val and not TEMPLATE_KEY.match(val):
            found[name.lower()] = val
    return found


def crawl_cfg() -> dict:
    from outreach.crawler import settings
    cfg = dict(settings.load()["crawl"])
    cfg["keep_html"] = True
    cfg["max_pages_per_site"] = max(cfg.get("max_pages_per_site", 8), 10)   # team/about pages as well as contact
    return cfg


def skip_domains() -> set:
    from outreach.crawler import settings
    return {d.lower() for d in settings.load().get("skip_domains", [])}


def slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")


# ── 1. discover: SellBird's web search → candidate companies ─────────────────────────────────────────────────

def search_phrases(cluster: dict, market: str, limit: int) -> list[str]:
    """Market-specific phrases: the cluster's '<country>' search hints, then '<buyer type> <market>'."""
    out = [h.replace("<country>", market) for h in cluster.get("search_hints", []) if "<country>" in h]
    out += [f"{b} {market}" for b in cluster.get("buyer_types", [])]
    seen, uniq = set(), []
    for p in out:
        if p.lower() not in seen:
            seen.add(p.lower())
            uniq.append(p)
    return uniq[:limit]


def candidate_ok(dom: str, name: str, known: list, skip: set) -> str:
    """'' when the domain may be researched, else why not."""
    from outreach.crawler.rules import BLOCKED_TLDS
    from finalize import duplicate_of
    from sellbird.collectors.discover import is_junk
    if not dom:
        return "no website"
    if any(dom == s or dom.endswith("." + s) for s in skip):
        return "skipped domain (settings.json skip_domains)"
    if dom.endswith(BLOCKED_TLDS):
        return "blocked country domain"
    if is_junk(dom, name):
        return "directory or aggregator"
    dup = duplicate_of({"company": name, "website": dom}, known)
    return dup or ""


async def _search(provider_key: str, env: dict, phrases: list[str], depth: int):
    import httpx
    from sellbird.collectors.discover import PROVIDERS, DiscoveryQuery, ProviderExhausted
    provider = PROVIDERS[provider_key]
    results, errors = [], []
    async with httpx.AsyncClient(timeout=httpx.Timeout(30.0), follow_redirects=True) as client:
        for phrase in phrases:
            try:
                found = await provider.fetch(client, env, DiscoveryQuery(term=phrase, depth=depth, limit=depth))
            except ProviderExhausted as e:
                errors.append(f"{phrase}: {e}")
                break
            except Exception as e:                                    # noqa: BLE001 - one phrase, reported
                errors.append(f"{phrase}: {type(e).__name__}: {e}")
                continue
            results += [(phrase, b) for b in found]
    return results, errors


def cmd_discover(a):
    load_sellbird()
    cl = find_cluster(a.cluster)
    info = country_info(a.market)
    if info.get("block"):
        raise SystemExit(f"{info['name']}: {info['block']}. Not researched.")
    env = provider_keys()
    prov = a.provider
    if prov == "auto":
        prov = next((p for p in FREE_PROVIDERS if KEY_NAMES[p].lower() in env), "")
    if not prov or KEY_NAMES[prov].lower() not in env:
        print("NO_SEARCH_KEY: no free SellBird search key in .env (TINYFISH_API_KEY or SERPER_API_KEY).\n"
              "Find candidate companies another way (the /sellbird-leads command uses Claude web search), save them as\n"
              '[{"company": "", "website": "", "source_url": ""}] and run the enrich step.')
        sys.exit(3)
    from finalize import known_companies
    from outreach.crawler.crawl import registrable
    phrases = search_phrases(cl, info["name"], a.max_queries)
    print(f"{len(phrases)} searches with {prov} (free tier) for {cl['name']} in {info['name']}:")
    for p in phrases:
        print("  -", p)
    hits, errors = asyncio.run(_search(prov, env, phrases, a.depth))

    known, skip = known_companies(), skip_domains()
    cands, dropped, seen = [], [], set()
    for phrase, b in hits:
        dom = domain(b.domain or b.website)
        site = registrable(dom) if dom else ""           # info.afi-usa.com and afi-usa.com are one company
        if not site or site in seen:
            continue
        seen.add(site)
        dom = site
        why = candidate_ok(dom, b.name, known, skip)
        if why:
            dropped.append({"company": b.name, "website": dom, "reason": why})
            continue
        cands.append({"company": b.name or dom, "website": b.website or f"https://{dom}", "source_url": b.source_url,
                      "found_by": f"SellBird {prov}: \"{phrase}\""})
    RUNS.mkdir(parents=True, exist_ok=True)
    out = Path(a.out) if a.out else RUNS / f"{cl['slug']}-sellbird-{slug(info['name'])}-{a.date}.candidates.json"
    out.write_text(json.dumps(cands, indent=1, ensure_ascii=False), encoding="utf-8")
    print(f"\n{len(cands)} candidate companies, {len(dropped)} dropped "
          f"({', '.join(sorted({d['reason'].split(':')[0] for d in dropped})) or 'none'}).")
    for e in errors[:5]:
        print("  ! search failed:", e)
    print(f"Candidates: {out}")
    print("These are search results, not leads: the enrich step reads each site, then a person-level review follows.")


# ── 2. enrich: crawl + SellBird people reader + product match → draft leads ──────────────────────────────────

def role_tier(title: str) -> int:
    if SELLING_ROLE.search(title or ""):
        return len(ROLE_TIERS)                       # they sell; a supplier wants whoever buys
    for i, pat in enumerate(ROLE_TIERS):
        if pat.search(title or ""):
            return i
    return len(ROLE_TIERS)


def rank_people(people: list[dict]) -> list[dict]:
    """Buyer first, then technical, then management; SellBird's own confidence breaks ties."""
    return sorted(people, key=lambda p: (role_tier(p.get("title", "")), -int(p.get("rank") or 0)))


def choose_contact(people: list[dict], usable) -> dict:
    """Picks the contact and the email to use.

    usable(name) -> [(rank, email, page)] from outreach.crawler.rules.usable_emails: rank 0 is that person's own
    published address, 1 a buying inbox, 3 a general one, 4 sales/service, 2 an address of someone not named.
    Only published addresses are used; nothing is guessed."""
    ranked = rank_people(people)
    for person in ranked:
        own = [e for e in usable(person["full_name"]) if e[0] == 0]
        if own:
            return {"person": person, "email": own[0][1], "page": own[0][2], "status": "VERIFIED_ON_SITE",
                    "rank": 0, "others": [e[1] for e in usable(None) if e[1] != own[0][1]]}
    emails = usable(None)
    inbox = next((e for e in emails if e[0] in (1, 3, 4)), None)
    return {"person": ranked[0] if ranked else None, "email": inbox[1] if inbox else "",
            "page": inbox[2] if inbox else "", "status": "GENERIC" if inbox else "",
            "rank": inbox[0] if inbox else None,
            "others": [e[1] for e in emails if not inbox or e[1] != inbox[1]]}


def contact_points(choice: dict) -> int:
    """0-15, the /lead-run 'contact' part: named buyer with a published email = full."""
    from outreach.crawler.rules import CONTACT_POINTS
    named = choice["person"] is not None
    if choice["rank"] is None:
        return 4 if named else 0
    pts = CONTACT_POINTS.get(choice["rank"], 5)
    if named and choice["rank"] != 0:
        pts += 2                                     # a name to put in the greeting, even via a shared inbox
    if named and role_tier(choice["person"].get("title", "")) == 0:
        pts += 1
    return min(15, pts)


def page_text(html: str) -> str:
    from bs4 import BeautifulSoup
    soup = BeautifulSoup(html, "lxml")
    for tag in soup(["script", "style", "noscript", "svg"]):
        tag.decompose()
    return soup.get_text(" ", strip=True)


def evidence_from(pages: list, index, keywords: list) -> dict:
    """Which of our products (or cluster keywords) the site's own pages mention, and where: `product_pages` maps
    each product to the first page that names it (products are found across all pages, so one page can't stand
    for all of them)."""
    from outreach.crawler.match import keyword_hits, match_products
    prods, kws, prod_pages, kw_page = [], [], {}, ""
    for url, html in pages:
        text = page_text(html)
        for p in match_products(text, index):
            if p not in prods:
                prods.append(p)
                prod_pages[p] = url
        for k in keyword_hits(text, keywords):
            if k not in kws:
                kws.append(k)
                kw_page = kw_page or url
    return {"products": prods, "keywords": kws, "product_pages": prod_pages,
            "product_page": prod_pages[prods[0]] if prods else "", "keyword_page": kw_page}


def evidence_text(products: list, pages: dict) -> str:
    """'Own site lists A, B (url1); C (url2).': each product with the page it was read on."""
    by_page: dict[str, list] = {}
    for p in products:
        by_page.setdefault(pages[p], []).append(p)
    return "Own site lists " + "; ".join(f"{', '.join(ps)} ({url})" for url, ps in by_page.items()) + "."


def describe(html_pages: list) -> str:
    from bs4 import BeautifulSoup
    for _, html in html_pages[:1]:
        soup = BeautifulSoup(html, "lxml")
        m = soup.find("meta", attrs={"name": "description"}) or soup.find("meta", attrs={"property": "og:description"})
        if m and m.get("content", "").strip():
            return m["content"].strip()[:300]
    return ""


def read_site(website: str, cfg: dict) -> dict:
    """One company site, read once: the app's crawler, then SellBird's people reader over the same pages."""
    from outreach.crawler.crawl import Crawler
    from outreach.crawler.rules import usable_emails
    from sellbird.collectors.people import find_people
    site = Crawler(cfg).crawl(website)
    if not site.get("ok"):
        return {"ok": False, "error": site.get("error") or "not reachable"}
    pages = site.get("html", [])
    try:
        people = find_people(pages, site["root"], site.get("site_name", ""))
    except Exception as e:                                            # noqa: BLE001 - one site, reported
        people, site["people_error"] = [], f"{type(e).__name__}"
    cache = {}

    def usable(name):
        if name not in cache:
            cache[name] = usable_emails(site, name, website)
        return cache[name]

    return {"ok": True, "site": site, "pages": pages, "people": people, "usable": usable,
            "choice": choose_contact(people, usable)}


def draft_lead(cand: dict, market: str, read: dict, index, keywords: list) -> dict:
    """A /lead-run lead with what the site itself shows. buyer_type, size, market, the review and the opening line
    are left for the person-level review (/sellbird-leads step 5)."""
    site, choice = read["site"], read["choice"]
    ev = evidence_from(read["pages"], index, keywords)
    person = choice["person"] or {}
    if ev["products"]:
        evidence = evidence_text(ev["products"][:6], ev["product_pages"])
        level, fit, ev_pts = "product", min(30, 14 + 4 * len(ev["products"])), min(25, 15 + 2 * len(ev["products"]))
    elif ev["keywords"]:
        evidence = f"Own site describes work in: {', '.join(ev['keywords'][:6])} ({ev['keyword_page']})."
        level, fit, ev_pts = "category", min(18, 6 + 3 * len(ev["keywords"])), min(12, 4 + 2 * len(ev["keywords"]))
    else:
        evidence, level, fit, ev_pts = "", "", 0, 0
    notes = []
    if person:
        notes.append(f"Contact read off the company's own page by SellBird ({person.get('source')}): "
                     f"\"{person.get('evidence', '').strip()[:120]}\".")
    others = [p for p in rank_people(read["people"]) if p is not person][:3]
    if others:
        notes.append("Also named on site: " + "; ".join(f"{p['full_name']} ({p.get('title') or 'no title'})"
                                                        for p in others) + ".")
    if cand.get("found_by"):
        notes.append(f"Found by {cand['found_by']}.")
    return {
        "company": cand.get("company") or site.get("site_name") or domain(cand["website"]),
        "website": cand["website"], "country": market, "city": "", "state": "", "buyer_type": "",
        "employees_estimate": "", "description": describe(read["pages"]),
        "products_matched": ", ".join(ev["products"]), "demand_evidence": evidence, "evidence_level": level,
        "contact_name": person.get("full_name", ""), "designation": person.get("title", ""),
        "contact_source_url": person.get("evidence_url", ""),
        "business_email": choice["email"], "email_status": choice["status"], "email_source_url": choice["page"],
        "other_emails": ", ".join(choice["others"][:4]), "pattern_email": "", "phone": "", "linkedin_url": "",
        "source_url": ev["product_page"] or ev["keyword_page"] or site["pages"][0],
        "other_source_urls": ", ".join(u for u in site["pages"][:6]),
        "score_breakdown": {"fit": fit, "evidence": ev_pts, "size": 0, "contact": contact_points(choice), "market": 0},
        "opening_line": "", "notes": " ".join(notes),
        "_review": "DRAFT from SellBird bridge: confirm it is a buyer, set buyer_type, size, market, fit/evidence, "
                   "opening line; then remove this field.",
    }


def _read_all(cands: list, cfg: dict) -> list:
    with ThreadPoolExecutor(max_workers=max(1, int(cfg.get("parallel_sites", 4)))) as pool:
        return list(pool.map(lambda c: read_site(c["website"], cfg), cands))


def cmd_enrich(a):
    load_sellbird()
    from finalize import known_companies
    from outreach.crawler.match import product_index
    from outreach.crawler import settings
    cl = find_cluster(a.cluster)
    info = country_info(a.market)
    if info.get("block"):
        raise SystemExit(f"{info['name']}: {info['block']}. Not researched.")
    cands = json.loads(Path(a.candidates).read_text(encoding="utf-8"))
    known, skip = known_companies(), skip_domains()
    todo, skipped = [], []
    for c in cands:
        why = candidate_ok(domain(c.get("website")), c.get("company") or "", known, skip)
        (skipped.append({**c, "reason": why}) if why else todo.append(c))
    prod_rows = products()
    index = product_index(cluster_products(cl), prod_rows, {k.lower(): v for k, v in cl.get("aliases", {}).items()})
    keywords = settings.load().get("category_keywords", {}).get(cl["id"], [])
    cfg = crawl_cfg()
    print(f"Reading {len(todo)} company sites ({len(skipped)} skipped before crawling)...")
    leads = []
    for c, r in zip(todo, _read_all(todo, cfg)):
        if not r["ok"]:
            skipped.append({**c, "reason": r["error"]})
            continue
        leads.append(draft_lead(c, info["name"], r, index, keywords))
    RUNS.mkdir(parents=True, exist_ok=True)
    out = Path(a.out) if a.out else RUNS / f"{cl['slug']}-sellbird-{slug(info['name'])}-{a.date}.json"
    out.write_text(json.dumps(leads, indent=1, ensure_ascii=False), encoding="utf-8")
    side = out.with_suffix(".skipped.json")
    side.write_text(json.dumps(skipped, indent=1, ensure_ascii=False), encoding="utf-8")
    named = sum(bool(l["contact_name"]) for l in leads)
    named_email = sum(l["email_status"] == "VERIFIED_ON_SITE" for l in leads)
    generic = sum(l["email_status"] == "GENERIC" for l in leads)
    evid = sum(l["evidence_level"] == "product" for l in leads)
    print(f"\n{len(leads)} draft leads: {named} with a named person ({named_email} with their own published email), "
          f"{generic} with a shared inbox only, {len(leads) - named_email - generic} with no usable email; "
          f"{evid} with our products on their own pages.")
    print(f"{len(skipped)} skipped (reasons in {side.name}).")
    print(f"Draft run file: {out}")
    print("Next: review every draft (buyer or not, buyer_type, scores, opening line), then tools/lead_run/finalize.py.")


# ── 3. contacts: fill missing contacts in an existing run file ───────────────────────────────────────────────

def improve_contact(lead: dict, people: list, usable) -> list:
    """Updates a reviewed lead in place when its site shows a better contact; returns the changed fields.

    Review decisions stand: names listed in the lead's 'rejected_contacts' are never brought back, and a contact
    is replaced only by someone in an equal or better role (buyer < technical < management < other) who brings
    their own published address. A missing email is filled with a shared inbox."""
    rejected = {str(n).strip().lower() for n in lead.get("rejected_contacts") or []}
    people = [p for p in people if p.get("full_name", "").strip().lower() not in rejected]
    ch = choose_contact(people, usable)
    person, own = ch["person"], ch["status"] == "VERIFIED_ON_SITE"
    cur = (lead.get("contact_name") or "").strip()
    has_own = (lead.get("email_status") or "").upper() == "VERIFIED_ON_SITE"
    changed = []
    if person and person["full_name"].strip().lower() != cur.lower():
        cur_tier = role_tier(lead.get("designation", "")) if cur else len(ROLE_TIERS) + 1
        if not cur or (own and not has_own and role_tier(person.get("title", "")) <= cur_tier):
            lead.update(contact_name=person["full_name"], designation=person.get("title", ""),
                        contact_source_url=person.get("evidence_url", ""))
            changed.append(f"contact -> {person['full_name']} ({person.get('title') or 'no title'})")
    take_email = (own and lead.get("contact_name") == (person or {}).get("full_name") and not has_own) or \
                 (ch["status"] == "GENERIC" and not lead.get("business_email"))
    if take_email and ch["email"] != lead.get("business_email"):
        if lead.get("business_email"):
            lead["other_emails"] = ", ".join(x for x in [lead.get("other_emails"), lead["business_email"]] if x)
        lead.update(business_email=ch["email"], email_status=ch["status"], email_source_url=ch["page"])
        changed.append(f"email -> {ch['email']}")
    if changed:
        bd = lead.get("score_breakdown")
        if isinstance(bd, dict):
            bd["contact"] = max(int(bd.get("contact") or 0), contact_points(ch))
        lead["notes"] = (str(lead.get("notes") or "") + " Contact updated by SellBird people reader.").strip()
    return changed


def cmd_contacts(a):
    load_sellbird()
    path = Path(a.run)
    leads = json.loads(path.read_text(encoding="utf-8"))
    want = [l for l in leads if l.get("website") and
            (not l.get("contact_name") or (l.get("email_status") or "").upper() != "VERIFIED_ON_SITE")]
    print(f"{len(want)} of {len(leads)} leads have no named contact with their own published email. Reading their sites...")
    cfg = crawl_cfg()
    reads = _read_all([{"website": l["website"]} for l in want], cfg)
    changed = 0
    for lead, r in zip(want, reads):
        if r["ok"]:
            fields = improve_contact(lead, r["people"], r["usable"])
            changed += len(fields)
            if fields:
                print(f"  {lead['company']}: {', '.join(fields)}")
    if changed:
        backup = path.with_suffix(f".before-sellbird-{dt.datetime.now():%Y%m%d-%H%M%S}.json")
        shutil.copy2(path, backup)
        path.write_text(json.dumps(leads, indent=1, ensure_ascii=False), encoding="utf-8")
        print(f"Updated {changed} fields. Old file kept as {backup.name}.")
    else:
        print("Nothing better found; the file is unchanged.")


def cmd_providers(_):
    env = provider_keys()
    for p in FREE_PROVIDERS:
        state = "ready" if KEY_NAMES[p].lower() in env else f"not set up: add {KEY_NAMES[p]}=... to .env"
        print(f"{p:9} {state}")
    print("Free sign-up, no card: TinyFish https://agent.tinyfish.ai/api-keys (500 searches/hour), "
          "Serper https://serper.dev (2,500 searches).")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    today = dt.date.today().isoformat()
    sub.add_parser("providers", help="which free SellBird search providers have a key").set_defaults(func=cmd_providers)
    d = sub.add_parser("discover", help="SellBird web search -> candidate companies")
    d.add_argument("cluster")
    d.add_argument("market")
    d.add_argument("--provider", default="auto", choices=("auto",) + FREE_PROVIDERS)
    d.add_argument("--max-queries", type=int, default=8)
    d.add_argument("--depth", type=int, default=10, help="results per search (10 = one page)")
    d.add_argument("--out")
    d.add_argument("--date", default=today)
    d.set_defaults(func=cmd_discover)
    e = sub.add_parser("enrich", help="read each candidate's site: people, emails, our products -> draft leads")
    e.add_argument("cluster")
    e.add_argument("market")
    e.add_argument("candidates")
    e.add_argument("--out")
    e.add_argument("--date", default=today)
    e.set_defaults(func=cmd_enrich)
    c = sub.add_parser("contacts", help="fill missing contacts in a run file (keeps a backup)")
    c.add_argument("run")
    c.set_defaults(func=cmd_contacts)
    a = ap.parse_args(argv)
    a.func(a)


if __name__ == "__main__":
    main()
