"""One lead search: up to `daily_target` leads with a published email, added to the master workbook.

  0. first priority: find emails for companies already on file that have none (emailfind.py); each one found
     counts toward the target, and the steps below only fill what is left
  1. pick the next enabled product cluster (rotation) and the 2 markets it has covered least
  2. discovery: headless Claude Code (existing Claude plan) proposes candidate buyers per market, in parallel
  3. drop blocked countries/domains, companies already on file, marketplaces and sanctions matches
  4. crawl each company's own site (honest bot, light: few pages, delays, backs off when refused)
  5. keep an email only if it was seen on the company's site, on its domain, not free-mail or an HR/privacy inbox,
     and the domain receives mail (MX)
  6. match the site to Sheetal's products, score (same 100-point scale as /lead-run), add the best ones
Every run leaves data/runs/daily-<date>-<cluster>.json (each candidate with its outcome) and a run-log.csv row.
"""
from __future__ import annotations

import csv
import io
import datetime as dt
import json
import logging
import re
import threading
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Callable, Optional

from .. import paths, storage
from ..workbook import MasterWorkbook, WorkbookLocked, append_leads
from . import crawl, discover, emailfind, match, rules
from . import settings as search_settings
from .leadrun import (BANNED, cluster_products, clusters, country_info, domain, duplicate_of, find_cluster, fit_from,
                      known_companies, priority_from, products, sanction_hits, sanctions_lists)

log = logging.getLogger(__name__)

STATE_FILE = paths.RUNS / "daily-state.json"
PENDING_FILE = paths.RUNS / "daily-pending.json"
RUN_LOG = paths.RUNS / "run-log.csv"
RUN_LOG_FIELDS = ["date", "cluster", "markets", "file", "leads", "A", "B", "C", "named_contact", "named_email",
                  "generic_only", "no_email", "rejected", "emails_found"]
CRAWLER_NOTE = "Added by daily crawler"

Progress = Callable[[str, Optional[int], Optional[int]], None]


class SearchError(Exception):
    """A search that can't start (nothing enabled, a blocked market...)."""


# --------------------------------------------------------------------------- state and history
def load_state() -> dict:
    try:
        state = json.loads(storage.read_text(STATE_FILE) or "{}")
    except json.JSONDecodeError:
        return {}
    return state if isinstance(state, dict) else {}


def save_state(state: dict) -> None:
    storage.write_text(STATE_FILE, json.dumps(state, indent=1, ensure_ascii=False, default=str))


def run_history() -> list[dict]:
    text = storage.read_text(RUN_LOG)           # a BOM Excel may have added is dropped
    return list(csv.DictReader(io.StringIO(text, newline=""))) if text else []


def _append_history(row: dict) -> None:
    """Adds a row to run-log.csv (shared with /lead-run). A history write must never undo a finished search."""
    try:
        rows = run_history() + [row]
        fields = RUN_LOG_FIELDS + [k for r in rows for k in r if k and k not in RUN_LOG_FIELDS]
        out = io.StringIO()
        w = csv.DictWriter(out, fieldnames=list(dict.fromkeys(fields)), extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)
        storage.write_text(RUN_LOG, out.getvalue())
    except Exception as e:  # noqa: BLE001 - a file open in Excel, or the database briefly unreachable
        log.warning("Couldn't update %s: %s", RUN_LOG.name, e)


# --------------------------------------------------------------------------- rotation
def enabled_clusters(cfg: dict) -> list[dict]:
    return [c for c in sorted(clusters(), key=lambda c: c.get("order", 99))
            if cfg["clusters"].get(c["id"], {}).get("enabled")]


def next_cluster(cfg: dict, key: str | None = None) -> dict:
    if key:
        cl = find_cluster(key)
        conf = cfg["clusters"].get(cl["id"], {})
        if not conf.get("enabled"):
            raise SearchError(f"{cl['id']} is switched off. Waiting for: {conf.get('waiting_for', 'its checks')}")
        return cl
    on = enabled_clusters(cfg)
    if not on:
        raise SearchError("No product group is switched on in settings.json.")
    ids = [c["id"] for c in on]
    last = load_state().get("last_cluster")
    return on[(ids.index(last) + 1) % len(on)] if last in ids else on[0]


def pick_markets(cfg: dict, cluster: dict, wanted: list[str] | None = None) -> list[str]:
    if wanted:
        names = []
        for m in wanted:
            info = country_info(m)
            if info.get("block"):
                raise SearchError(f"{info['name']}: {info['block']}")
            names.append(info["name"])
        return names
    covered = Counter()
    for row in run_history():
        if row.get("cluster") == cluster["id"]:
            covered.update(m for m in row.get("markets", "").split(";") if m)
    pool = [country_info(m)["name"] for m in cfg["markets"] if not country_info(m).get("block")]
    pool.sort(key=lambda m: (covered[m], cfg["markets"].index(m) if m in cfg["markets"] else 99))
    chosen = pool[: max(1, int(cfg.get("markets_per_run") or 1))]
    if not chosen:
        raise SearchError("No market to search: every market in settings.json is blocked or the list is empty.")
    return chosen


def preview(cfg: dict | None = None) -> dict:
    """What the next search will do, for the dashboard."""
    cfg = cfg or search_settings.load()
    try:
        cl = next_cluster(cfg)
        return {"cluster": {"id": cl["id"], "name": cl["name"]}, "markets": pick_markets(cfg, cl)}
    except SearchError as e:
        return {"error": str(e)}


def cluster_overview(cfg: dict | None = None) -> list[dict]:
    cfg = cfg or search_settings.load()
    return [{"id": c["id"], "name": c["name"], "enabled": bool(cfg["clusters"].get(c["id"], {}).get("enabled")),
             "waiting_for": cfg["clusters"].get(c["id"], {}).get("waiting_for", "")}
            for c in sorted(clusters(), key=lambda c: c.get("order", 99))]


# --------------------------------------------------------------------------- parked leads (Excel was open)
def merge_pending(store: MasterWorkbook) -> int:
    text = storage.read_text(PENDING_FILE)
    if not text:
        return 0
    rows = json.loads(text)
    try:
        added = store.edit(lambda wb: append_leads(wb, rows))
    except WorkbookLocked:
        log.info("%d parked leads still waiting: the workbook is open in Excel", len(rows))
        return 0
    storage.delete(PENDING_FILE)
    log.info("Added %d parked leads from an earlier search", len(added))
    return len(added)


def _pending_as_known() -> list[tuple]:
    """Parked rows in the same shape as known_companies(), so the next search doesn't find them again."""
    try:
        rows = json.loads(storage.read_text(PENDING_FILE) or "[]")
    except json.JSONDecodeError:
        return []
    return [(r.get("Company") or "", domain(r.get("Website")), domain(r.get("Primary email")), r.get("Country"),
             PENDING_FILE.name) for r in rows]


def _park(rows: list[dict]) -> None:
    parked = json.loads(storage.read_text(PENDING_FILE) or "[]")
    storage.write_text(PENDING_FILE, json.dumps(parked + rows, ensure_ascii=False, indent=1, default=str))


# --------------------------------------------------------------------------- the run
def run(store: MasterWorkbook, *, cluster: str | None = None, markets: list[str] | None = None,
        per_market: int | None = None, target: int | None = None, candidates_file: str | None = None,
        dry_run: bool = False, progress: Progress | None = None) -> dict:
    """Runs one search. Returns a summary dict (also saved as the state's last_result)."""
    say = progress or (lambda *_: None)
    cfg = search_settings.load()
    per_market = per_market or cfg["candidates_per_market"]
    target = target or cfg["daily_target"]
    today = dt.date.today()
    if not storage.cloud():
        paths.RUNS.mkdir(parents=True, exist_ok=True)
    if not dry_run:
        merge_pending(store)

    # ---- first priority: emails for companies already on file (skipped when a cluster or file is forced)
    recovered = {"tried": 0, "found": 0, "leads": [], "hunter_used": 0, "error": None}
    if not cluster and not candidates_file:
        from ..leads import Leads
        recovered = emailfind.find(store, Leads(store).all()[1], cfg, limit=target, dry_run=dry_run, progress=say)
    target -= recovered["found"]
    if target <= 0:
        return _finish_recovered_only(recovered, today, dry_run)

    say("Choosing products and markets", None, None)
    cl = next_cluster(cfg, cluster)
    conf = cfg["clusters"].get(cl["id"], {})
    markets = pick_markets(cfg, cl, markets)
    prod_rows = products()
    excluded = set(conf.get("exclude_products", []))
    names = [n for n in cluster_products(cl) if n not in excluded]
    aliases = {k.lower(): v for k, v in cl.get("aliases", {}).items()}
    index = match.product_index(names, prod_rows, aliases)
    keywords = cfg["category_keywords"].get(cl["id"], [])
    run_file = paths.RUNS / f"daily-{today.isoformat()}-{cl['id']}.json"
    log.info("Search: %s %s | markets: %s | target %d", cl["id"], cl["name"], ", ".join(markets), target)
    known = known_companies() + _pending_as_known()

    # ---- discovery
    if candidates_file:
        raw = json.loads(Path(candidates_file).read_text(encoding="utf-8"))
        raw = raw.get("results", raw) if isinstance(raw, dict) else raw
        candidates = [c.get("candidate", c) for c in raw]
    else:
        done_markets: list[str] = []
        say(f"Searching the web for buyers in {', '.join(markets)}", 0, len(markets))

        def research(market: str) -> list[dict]:
            on_file = [f"{n} ({d})" if d else n for n, d, _, country, _ in known
                       if str(country or "").lower() == market.lower()]
            found, meta = discover.discover(cl, names, market, on_file, per_market, cfg["discovery_timeout_minutes"])
            if (meta.get("turns") or 99) <= 2:   # answered from memory without searching: ask once more
                log.info("%s: answered without searching; retrying once", market)
                found, meta = discover.discover(cl, names, market, on_file, per_market, cfg["discovery_timeout_minutes"])
            log.info("%s: %d candidates %s", market, len(found), meta)
            done_markets.append(market)
            say(f"Searching the web for buyers ({len(done_markets)}/{len(markets)} markets done)", len(done_markets), len(markets))
            if meta.get("error") and not found:
                raise SearchError(f"{market}: {meta['error']}")
            return found

        with ThreadPoolExecutor(len(markets)) as pool:
            futures = [pool.submit(research, m) for m in markets]
            candidates, errors = [], []
            for f in futures:
                try:
                    candidates += f.result()
                except SearchError as e:
                    errors.append(str(e))
        if not candidates:
            raise SearchError("The web search found no candidates. " + "; ".join(errors))

    candidates = [_clean_candidate(c) for c in candidates if isinstance(c, dict)]

    # ---- cheap checks before crawling
    say("Checking candidates (duplicates, country rules, sanctions)", None, None)
    entities, _, sanctions_date = sanctions_lists()
    skip = tuple(cfg["skip_domains"])
    results, seen = [], set()
    for c in candidates:
        reason = precheck(c, known, seen, skip) or sanctions_reason(c, entities)
        results.append({"candidate": c, "status": "rejected" if reason else "to_crawl", "reason": reason})

    # ---- crawl
    todo = [r for r in results if r["status"] == "to_crawl"]
    counter = {"done": 0}
    counter_lock = threading.Lock()
    say(f"Reading company websites (0/{len(todo)})", 0, len(todo))

    def visit(r: dict) -> dict:
        c = r["candidate"]
        hints = [c.get(k) for k in ("email_source_url", "contact_source_url", "source_url")]   # checked in crawl
        site = crawl.Crawler(cfg["crawl"]).crawl(c["website"], hints)
        with counter_lock:
            counter["done"] += 1
            done = counter["done"]
        say(f"Reading company websites ({done}/{len(todo)})", done, len(todo))
        return site

    with ThreadPoolExecutor(cfg["crawl"]["parallel_sites"]) as pool:
        sites = list(pool.map(visit, todo))

    # ---- qualify and score
    say("Scoring leads", None, None)
    eu_excluded = set(conf.get("exclude_products_eu", []))
    for r, site in zip(todo, sites):
        _qualify(r, site, cl, cfg, names, eu_excluded, aliases, index, keywords, prod_rows, today)
    qualified = sorted((r for r in results if r["status"] == "qualified"), key=lambda r: -r["score"])
    chosen = qualified[:target]
    for r in qualified[target:]:
        r.update(status="extra", reason="over the daily target (kept in the run file)")

    # ---- write
    parked = False
    if chosen and not dry_run:
        say(f"Adding {len(chosen)} new leads to the workbook", None, None)
        rows = [r["row"] for r in chosen]
        try:
            added = dict((row["Company"], lead_id) for lead_id, row in store.edit(lambda wb: append_leads(wb, rows)))
        except WorkbookLocked:
            _park(rows)
            parked, added = True, {}
            log.warning("Workbook open in Excel: %d leads parked until it is closed", len(rows))
        for r in chosen:
            r["id"] = added.get(r["row"]["Company"])
            r["status"] = "added" if r["id"] else ("parked" if parked else "skipped (already on file)")

    try:      # the leads are already in the workbook: a run file that can't be written must not undo the search
        storage.write_text(run_file, json.dumps({"date": today.isoformat(), "cluster": cl["id"], "markets": markets,
                                                "sanctions_lists": sanctions_date, "results": results},
                                               ensure_ascii=False, indent=1, default=str))
    except Exception as e:  # noqa: BLE001
        log.warning("Couldn't save the run file %s: %s", run_file.name, e)
    added_rows = [r for r in chosen if r.get("status") == "added"]
    rejected = Counter(re.split(r"\s*\(| '|:", r["reason"])[0] for r in results if r["status"] == "rejected")
    summary = {
        "date": today.isoformat(), "finished": dt.datetime.now().isoformat(timespec="seconds"),
        "cluster": {"id": cl["id"], "name": cl["name"]}, "markets": markets, "dry_run": dry_run,
        "candidates": len(candidates), "qualified": len(qualified), "added": len(added_rows),
        "parked": len(chosen) if parked else 0, "rejected": dict(rejected.most_common()), "run_file": run_file.name,
        "emails_found": recovered["found"], "emails_tried": recovered["tried"], "email_leads": recovered["leads"],
        "leads": [{"id": r.get("id"), "company": r["row"]["Company"], "country": r["row"]["Country"],
                   "email": r["row"]["Primary email"], "products": r["row"]["Recommended products"],
                   "score": r["score"]} for r in chosen],
    }
    if not dry_run:
        state = load_state()
        state.update(last_cluster=cl["id"], last_run=today.isoformat(), last_result=summary)
        save_state(state)
        named = sum(1 for r in chosen if r["row"]["Email type"] == "Named person")
        _append_history({"date": today.isoformat(), "cluster": cl["id"], "markets": ";".join(markets),
                         "file": run_file.name, "leads": len(chosen),
                         **{p: sum(priority_from(r["score"]) == p for r in chosen) for p in "ABC"},
                         "named_contact": sum(1 for r in chosen if r["candidate"].get("contact_name")),
                         "named_email": named, "generic_only": len(chosen) - named, "no_email": 0,
                         "rejected": sum(rejected.values()), "emails_found": recovered["found"]})
    log.info("Search done: %d candidates -> %d qualified -> %d added%s", len(candidates), len(qualified),
             len(added_rows), f" ({summary['parked']} parked)" if parked else "")
    return summary


def precheck(c: dict, known: list, seen: set, skip: tuple) -> str:
    """Why a candidate is dropped before its website is read ("" = keep). Adds its domain to `seen`."""
    d = domain(c.get("website"))
    info = country_info(c.get("country"))
    reason = ""
    if not (c.get("company") and d):
        reason = "missing company or website"
    elif c.get("country") and info.get("block"):
        reason = info["block"]
    elif d.endswith(rules.BLOCKED_TLDS):
        reason = "website on a blocked country's domain (e.g. a German or Canadian parent company)"
    elif any(d == s or d.endswith("." + s) for s in skip):
        reason = "marketplace or directory, not the company's own site"
    elif d in seen:
        reason = "duplicate within this search"
    elif dup := duplicate_of(c, known):
        reason = dup
    seen.add(d)
    return reason


def sanctions_reason(c: dict, entities: list) -> str:
    hits = sanction_hits(c["company"], entities, 0.9) if c.get("company") else []
    return "POSSIBLE SANCTIONS MATCH: " + "; ".join(hits) if hits else ""


def _clean_candidate(c: dict) -> dict:
    """Claude's JSON as plain trimmed strings (numbers become text, lists are joined, null is empty)."""
    out = {}
    for k, v in c.items():
        if isinstance(v, list):
            v = ", ".join(str(x) for x in v if x is not None)
        out[str(k)] = "" if v is None else str(v).strip()
    return out


def _finish_recovered_only(recovered: dict, today: dt.date, dry_run: bool) -> dict:
    """The day's target was met by emails found for companies already on file: no new-company search today
    (the product-group rotation stays where it is)."""
    summary = {"date": today.isoformat(), "finished": dt.datetime.now().isoformat(timespec="seconds"),
               "cluster": None, "markets": [], "dry_run": dry_run, "candidates": 0, "qualified": 0, "added": 0,
               "parked": 0, "rejected": {}, "run_file": None, "leads": [],
               "emails_found": recovered["found"], "emails_tried": recovered["tried"], "email_leads": recovered["leads"]}
    if not dry_run:
        state = load_state()
        state.update(last_run=today.isoformat(), last_result=summary)
        save_state(state)
        _append_history({"date": today.isoformat(), "cluster": "", "markets": "", "leads": 0,
                         "emails_found": recovered["found"]})
    log.info("Search done: %d emails found for companies on file; no new-company search needed", recovered["found"])
    return summary


def _qualify(r, site, cl, cfg, names, eu_excluded, aliases, index, keywords, prod_rows, today) -> None:
    """Fills r with the email choice, product match, score and the workbook row (or a rejection reason)."""
    c = r["candidate"]
    info = country_info(c.get("country"))
    r["site"] = {"ok": site["ok"], "pages": site["pages"], "emails": sorted(site["emails"]), "error": site["error"]}
    if not site["ok"]:
        r.update(status="rejected", reason=f"website not readable: {site['error']}")
        return
    usable = rules.usable_emails(site, c.get("contact_name"), requested=c.get("website"))
    if not usable:
        seen = sorted(site["emails"])[:4]
        r.update(status="rejected", reason="no usable email published on the company's own site"
                 + (f" (seen: {', '.join(seen)})" if seen else ""))
        return
    rank, email, page = usable[0]
    eu = info.get("region") == "EU"
    allowed = [n for n in names if not (eu and n in eu_excluded)]
    site_products = [p for p in match.match_products(site["text"], index) if p in allowed]
    claude_products = [aliases.get(p.strip().lower(), p.strip()) for p in str(c.get("products_matched") or "").split(",")]
    claude_products = [p for p in claude_products if p in allowed]
    hits = match.keyword_hits(site["text"], keywords)
    total, breakdown = rules.score(cl, c, site_products, claude_products, hits, rank, info.get("ok"))
    recommended = list(dict.fromkeys(site_products + claude_products)) or \
        [n for n in allowed if str(prod_rows[n].get("Priority", "")).startswith("1")][:2] or allowed[:2]
    opening = (c.get("opening_line") or "").strip()
    if not opening or BANNED.search(opening):
        opening = (f"We supply {' and '.join(recommended[:2])} from India and quote against your own specification, "
                   "with COA and SDS, starting with a sample.")
    evidence = (f"site mentions {', '.join(site_products[:5])}" if site_products else
                (c.get("demand_evidence") or "").strip()[:200] or f"category keywords: {', '.join(hits)}")
    notes = [f"{CRAWLER_NOTE} {today.isoformat()} ({cl['id']}, score {total}, priority {priority_from(total)}).",
             f"Evidence: {evidence}."]
    if c.get("contact_name"):
        notes.append(f"Contact: {c['contact_name']}" + (f", {c['designation']}" if c.get("designation") else "") + ".")
    if info.get("flag"):
        notes.append(info["flag"])
    if info.get("unknown"):
        notes.append("No country email rule on file: check before emailing.")
    if eu and eu_excluded & set(names):
        notes.append(f"EU: don't pitch {', '.join(sorted(eu_excluded))}.")
    if info.get("channel") == "Email (consent request)":
        next_action = "Ready to email: consent request only"
    elif info.get("ok") != "Yes":
        next_action = "Check country email rule first"
    else:
        next_action = "Ready to email"
    bt = (c.get("buyer_type") or "").lower()
    link = lambda i: prod_rows[recommended[i]].get("Email link (tracked)") if len(recommended) > i else None  # noqa: E731
    r["score"], r["breakdown"] = total, breakdown
    r["row"] = {
        "Segment": f"{cl['name']} ({cl['id']})", "Company": c["company"].strip(), "Website": c["website"].strip(),
        "Country": info["name"], "Region": info.get("region"), "City": c.get("city") or None,
        "State / region": c.get("state") or None, "Industry": c.get("industry") or cl["name"],
        "Employees": rules.employees(c.get("employees_estimate")),
        "Buyer type": "Distributor / importer" if "distribut" in bt or "import" in bt else
                      "Contract manufacturer" if "contract" in bt or "cdmo" in bt else "Manufacturer",
        "Fit (1-5)": fit_from(total), "Primary email": email,
        "Email type": "Named person" if rank in rules.PERSON_RANKS else "Role / generic", "Mail server check": "OK",
        "Other emails found": ", ".join(e for _, e, _ in usable[1:6]) or None, "Email found on": page,
        "Website check": "emails found", "Phone": c.get("phone") or None,
        "OK to cold email": info.get("ok"), "Channel": info.get("channel"), "Email rule (country)": info.get("rule"),
        "Next action": next_action, "Recommended products": ", ".join(recommended[:4]),
        "Product link 1": link(0), "Product link 2": link(1), "Pitch notes": opening,
        "Send status": "Not sent", "Sequence step": 0, "Replied?": "No", "Notes": " ".join(notes),
        "Company description": (c.get("description") or "").strip() or None,
    }
    if total >= cfg["min_score"]:
        r["status"] = "qualified"
    else:
        r.update(status="rejected", reason=f"score {total} below {cfg['min_score']}")
