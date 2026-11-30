"""The lead search behind the dashboard's "Find leads" button. No schedule: it runs only when someone clicks.

It runs in short steps (each well under a minute) that the open dashboard page asks for one after another, so it
works the same on Vercel (where a request may not run long) and on the PC. Closing the page pauses the search;
opening the dashboard again continues it.

  1. emails: companies already on file without an email: their own website, then Hunter's free credits
  2. new companies, one of two ways:
       crawler    public member directories and exhibitor lists (seeds.json) -> the companies' websites
       my Claude  the user runs the research prompt in their own claude.ai chat and pastes the answer back
  3. each company is checked: duplicates, country rules, sanctions lists, its own website (an email published on
     its own domain), products matched, score (same rules as before)
  4. the best ones are added to the workbook, up to the daily target (emails found in step 1 count toward it)
"""
from __future__ import annotations

import datetime as dt
import json
import logging
import re
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

from . import paths, storage
from .crawler import crawl, discover, emailfind, match, pipeline, seeds
from .crawler import settings as search_settings
from .crawler.leadrun import (cluster_products, country_info, countries, domain, duplicate_of, find_cluster,
                              known_companies, priority_from, products, sanctions_lists)
from .integrations import hunter as hunter_api
from .leads import LeadError, Leads
from .workbook import MasterWorkbook, WorkbookLocked, append_leads

log = logging.getLogger(__name__)

JOB_FILE = paths.RUNS / "search-job.json"
SITES_PER_STEP = 3                     # websites read at the same time in one step
STEP_CRAWL = {"max_seconds_per_site": 30, "timeout_seconds": 10}
LEASE_SECONDS = 90                     # one page drives a search at a time
PAUSED_MINUTES = 3                     # no step for this long: the page was closed, the search is paused
ABANDON_HOURS = 24
MAX_TO_CHECK = 60                      # company websites read per search, at most
SEEDS_PER_SEARCH = 4
PROFILES_PER_SEARCH = 24               # member profile pages read per directory per search
REMEMBER_DAYS = 120                    # a company the crawler checked isn't checked again for this long
INDIAN = re.compile(r"\b(pvt\.?|private limited)\b", re.I)
CLAUDE_URL = "https://claude.ai/new"
TLD_COUNTRY = {"uk": "United Kingdom", "ae": "United Arab Emirates", "sa": "Saudi Arabia", "au": "Australia",
               "nl": "Netherlands", "fr": "France", "es": "Spain", "it": "Italy", "be": "Belgium", "pl": "Poland",
               "ie": "Ireland", "se": "Sweden", "dk": "Denmark", "pt": "Portugal", "at": "Austria", "us": "United States",
               "ch": "Switzerland", "nz": "New Zealand", "sg": "Singapore", "za": "South Africa", "in": "India",
               "de": "Germany", "ca": "Canada", "fi": "Finland", "no": "Norway", "gr": "Greece", "cz": "Czech Republic"}

_sanctions: dict = {}


class Busy(Exception):
    """Another page is running this search's next step."""


def _now() -> str:
    return dt.datetime.now().isoformat(timespec="seconds")


def _minutes_since(iso: str | None) -> float:
    try:
        return (dt.datetime.now() - dt.datetime.fromisoformat(str(iso))).total_seconds() / 60
    except (TypeError, ValueError):
        return float("inf")


# --------------------------------------------------------------------------- helpers
def infer_country(site: dict, website: str) -> str:
    """The company's country from its website's domain (acme.co.uk) or, failing that, the country named most often
    on the pages read (the address on the contact page). "" when unclear."""
    tld = domain(website).rsplit(".", 1)[-1]
    if tld in TLD_COUNTRY:
        return TLD_COUNTRY[tld]
    text = (site.get("text") or "")[:400_000]
    table, _ = countries()
    names = sorted({info["name"] for info in table.values() if info.get("name")})
    counts = Counter()
    for name in names:
        n = len(re.findall(rf"(?<![A-Za-z]){re.escape(name)}(?![A-Za-z])", text))
        if n:
            counts[name] = n
    if not counts:
        return ""
    (best, n), *rest = counts.most_common(2) + [("", 0)]
    return best if n >= 2 and n >= 2 * rest[0][1] else ""


def _sanction_entities() -> tuple[list, str]:
    if not _sanctions or time.time() - _sanctions["at"] > 12 * 3600:
        entities, _, stamp = sanctions_lists()
        _sanctions.update(at=time.time(), entities=entities, stamp=stamp)
    return _sanctions["entities"], _sanctions["stamp"]


def _lead_fields(lead: dict) -> dict:
    return {k: lead.get(k) for k in ("ID", "Company", "Website", "Country", "Channel", "OK to cold email",
                                     "Email found on")}


def _cluster_context(cluster_id: str, cfg: dict) -> dict:
    cl = find_cluster(cluster_id)
    conf = cfg["clusters"].get(cl["id"], {})
    prod_rows = products()
    excluded = set(conf.get("exclude_products", []))
    names = [n for n in cluster_products(cl) if n not in excluded]
    aliases = {k.lower(): v for k, v in cl.get("aliases", {}).items()}
    return {"cl": cl, "names": names, "aliases": aliases, "prod_rows": prod_rows,
            "index": match.product_index(names, prod_rows, aliases),
            "keywords": cfg["category_keywords"].get(cl["id"], []),
            "eu_excluded": set(conf.get("exclude_products_eu", []))}


def _blocked(country: str) -> bool:
    return bool(country and country != "*" and country_info(country).get("block"))


def _indian(c: dict) -> bool:
    """Indian suppliers are likely competitors, not buyers (exhibitor lists include many)."""
    return (domain(c.get("website")).endswith(".in") or bool(INDIAN.search(c.get("company") or ""))
            or (c.get("country") or "").lower() == "india")


# --------------------------------------------------------------------------- the search
class SearchJobs:
    def __init__(self, store: MasterWorkbook):
        self.store = store

    # ------------------------------------------------------------------ record
    def _load(self) -> dict | None:
        try:
            job = json.loads(storage.read_text(JOB_FILE) or "null")
        except ValueError:
            return None
        return job if isinstance(job, dict) else None

    def _save(self, job: dict) -> None:
        storage.write_text(JOB_FILE, json.dumps(job, ensure_ascii=False, default=str))

    @staticmethod
    def view(job: dict | None) -> dict | None:
        """What the page needs about a search (not the full per-company record)."""
        if not job:
            return None
        paused = job["status"] == "running" and _minutes_since(job.get("updated")) > PAUSED_MINUTES
        qualified = sum(1 for r in job.get("candidates", []) if r.get("status") == "qualified")
        return {"id": job["id"], "mode": job["mode"], "status": job["status"], "paused": paused,
                "phase": job["phase"], "label": job.get("label", ""), "done": job.get("done"), "total": job.get("total"),
                "cluster": job.get("cluster"), "markets": job.get("markets"), "started": job.get("created"),
                "emails_found": len(job.get("emails", {}).get("found", [])), "qualified": qualified,
                "note": job.get("note"), "error": job.get("error"), "summary": job.get("summary")}

    # ------------------------------------------------------------------ status for the dashboard
    def status(self) -> dict:
        cfg = search_settings.load()
        state = pipeline.load_state()
        job = self._load()
        running = bool(job and job["status"] == "running" and _minutes_since(job.get("created")) < ABANDON_HOURS * 60)
        last_error = None
        if job and job["status"] == "failed":
            last_error = {"when": job.get("updated"), "message": job.get("error") or "The search stopped."}
        progress = {"phase": job.get("label"), "done": job.get("done"), "total": job.get("total"),
                    "started": job.get("created")} if running else None
        markets = [country_info(m)["name"] for m in cfg["markets"] if not country_info(m).get("block")]
        return {"running": running, "progress": progress, "job": self.view(job) if job else None,
                "last_result": state.get("last_result"), "last_error": last_error, "next_run": None,
                "daily_target": cfg["daily_target"], "next_search": pipeline.preview(cfg),
                "clusters": pipeline.cluster_overview(cfg), "markets": markets, "claude_url": CLAUDE_URL,
                "seeds": {c: len(v) for c, v in seeds.load().items()}}

    # ------------------------------------------------------------------ "Search with my Claude": the prompt
    def claude_prompt(self, cluster_id: str | None, market: str | None) -> dict:
        cfg = search_settings.load()
        cl = pipeline.next_cluster(cfg, cluster_id or None)
        market = country_info(market)["name"] if market else pipeline.pick_markets(cfg, cl)[0]
        if _blocked(market):
            raise LeadError(f"{market}: {country_info(market)['block']}")
        ctx = _cluster_context(cl["id"], cfg)
        on_file = [f"{n} ({d})" if d else n for n, d, _, country, _ in known_companies()
                   if str(country or "").lower() == market.lower()]
        n = cfg["candidates_per_market"]
        prompt = discover.BRIEF.format(
            n=n, market=market, products=", ".join(ctx["names"]), icp=cl["icp"],
            buyer_types=", ".join(cl.get("buyer_types", [])), evidence_hint=cl.get("evidence_hint", ""),
            search_hints="; ".join(h.replace("<country>", market) for h in cl.get("search_hints", [])),
            known="; ".join(on_file) or "(none)", searches=max(8, n))
        return {"prompt": prompt, "cluster": {"id": cl["id"], "name": cl["name"]}, "market": market,
                "claude_url": CLAUDE_URL}

    # ------------------------------------------------------------------ start
    def start(self, mode: str, cluster_id: str | None = None, market: str | None = None, answer: str | None = None,
              find_emails: bool = True) -> dict:
        if mode not in ("crawler", "claude", "emails"):
            raise LeadError("Unknown search type.")
        current = self._load()
        if current and current["status"] == "running" and _minutes_since(current.get("created")) < ABANDON_HOURS * 60:
            raise LeadError("A search is already running. Wait for it, or stop it first.")
        cfg = search_settings.load()
        target = cfg["daily_target"]
        cl = pipeline.next_cluster(cfg, cluster_id or None)
        state = pipeline.load_state()
        job = {"id": dt.datetime.now().strftime("%Y%m%d-%H%M%S"), "mode": mode, "status": "running",
               "created": _now(), "updated": _now(), "lease_until": 0, "target": target, "remaining": target,
               "cluster": {"id": cl["id"], "name": cl["name"]}, "markets": [],
               "emails": {"todo": [], "results": {}, "found": [], "tried": 0, "hunter_used": 0},
               "seeds": {"todo": [], "used": []}, "seed_offsets": {}, "candidates": [], "seen": [], "done": 0,
               "total": 0}

        if mode == "claude":
            self.store.read(lambda wb: None)
            market = country_info(market)["name"] if market else pipeline.pick_markets(cfg, cl)[0]
            found = discover.extract_json_array(answer or "")
            if not found:
                raise LeadError("Couldn't find the list of companies in that answer. Paste Claude's whole answer, "
                                "including the part in [ ... ].")
            job["markets"] = [market]
            job["candidates"] = [{"candidate": {**{"country": market}, **pipeline._clean_candidate(c)}, "status": "new",
                                  "reason": ""} for c in found][:MAX_TO_CHECK]
        elif mode == "crawler":
            picked = seeds.pick(cl["id"], state.get("seed_last_used", {}), SEEDS_PER_SEARCH, blocked=_blocked)
            job["seeds"]["todo"] = picked
            job["markets"] = sorted({s.get("country") or "*" for s in picked} - {"*"})

        if find_emails or mode == "emails":
            self.store.read(lambda wb: None)
            conf = emailfind.settings(cfg)
            if conf["enabled"]:
                rows = Leads(self.store).all()[1]
                todo = emailfind.queue(rows, conf, emailfind.load_state(), dt.date.today())
                job["emails"]["todo"] = [_lead_fields(r) for r in todo[: min(target * 3, conf["max_per_run"])]]
        if mode == "emails" and not job["emails"]["todo"]:
            raise LeadError("No company on file is due for an email search right now.")
        if mode == "crawler" and not job["seeds"]["todo"] and not job["emails"]["todo"]:
            raise LeadError(f"No directories are set up yet for {cl['name']} (outreach/crawler/seeds.json).")
        self._enter(job, "emails" if job["emails"]["todo"] else self._after_emails(job))
        self._save(job)
        return self.view(job)

    def stop(self) -> dict | None:
        job = self._load()
        if job and job["status"] == "running":
            job.update(status="stopped", updated=_now(), label="Stopped", lease_until=0)
            self._save(job)
        return self.view(job)

    # ------------------------------------------------------------------ one step
    def step(self, job_id: str) -> dict:
        # Claim the step atomically: two pages (or two Vercel instances) can't both run the same step.
        with storage.local_lock():
            text, version = storage.read_text_versioned(JOB_FILE)
            try:
                job = json.loads(text or "null")
            except ValueError:
                job = None
            if not isinstance(job, dict) or job.get("id") != job_id:
                raise LeadError("This search is no longer running.")
            if job["status"] != "running":
                return self.view(job)
            if float(job.get("lease_until") or 0) > time.time():
                raise Busy()
            job["lease_until"] = time.time() + LEASE_SECONDS
            job["updated"] = _now()
            if not storage.write_text_if(JOB_FILE, json.dumps(job, ensure_ascii=False, default=str), version):
                raise Busy()
        started = time.monotonic()
        try:
            # the shared /lead-run helpers (duplicates, Products tab) read the working copy of the workbook:
            # bring it up to date first (on Vercel a new instance has none yet)
            self.store.read(lambda wb: None)
            while job["status"] == "running":
                heavy = getattr(self, "_phase_" + job["phase"])(job)
                if heavy or time.monotonic() - started > 8:
                    break
        except WorkbookLocked:
            job["note"] = "The workbook is open in Excel: close it there and the search continues."
        except Exception as e:  # noqa: BLE001 - shown on the page; details in the log
            log.exception("Search step failed")
            job.update(status="failed", error=str(e) if isinstance(e, (SystemExit, LeadError)) else
                       f"{type(e).__name__}: {e}", label="Stopped")
        job["lease_until"] = 0
        job["updated"] = _now()
        self._save(job)
        return self.view(job)

    # ------------------------------------------------------------------ phases
    LABELS = {"emails": "Finding emails for companies on file", "hunter": "Checking Hunter for missing emails",
              "write_emails": "Saving the emails found", "seeds": "Reading member directories",
              "check": "Checking the companies", "crawl": "Reading company websites", "write": "Adding new leads",
              "finish": "Finishing", "done": "Done"}

    def _enter(self, job: dict, phase: str, total: int | None = None) -> None:
        job["phase"], job["label"], job["done"], job["total"] = phase, self.LABELS[phase], 0, total

    def _after_emails(self, job: dict) -> str:
        if job["remaining"] <= 0 or job["mode"] == "emails":
            return "finish"
        if job["mode"] == "crawler":
            return "seeds" if job["seeds"]["todo"] else "finish"
        return "check"

    def _crawl_cfg(self, cfg: dict, pages: int | None = None) -> dict:
        out = {**cfg["crawl"], **STEP_CRAWL}
        if pages:
            out["max_pages_per_site"] = pages
        return out

    def _phase_emails(self, job: dict) -> bool:
        cfg = search_settings.load()
        conf = emailfind.settings(cfg)
        todo = job["emails"]["todo"]
        job["total"] = job["total"] or len(todo)
        batch, crawl_cfg = todo[:SITES_PER_STEP], self._crawl_cfg(cfg, conf["max_pages_per_site"])

        def visit(lead):
            hint = lead.get("Email found on") if str(lead.get("Email found on") or "").startswith("http") else None
            return crawl.Crawler(crawl_cfg).crawl(lead["Website"], [hint])

        with ThreadPoolExecutor(max(1, len(batch))) as pool:
            sites = list(pool.map(visit, batch))
        for lead, site in zip(batch, sites):
            pick = emailfind._pick(site, lead) if site["ok"] else None
            job["emails"]["results"][lead["ID"]] = {"lead": lead, "pick": list(pick) if pick else None,
                                                    "via": "website" if pick else None, "error": site["error"]}
        del todo[: len(batch)]
        job["done"] += len(batch)
        job["emails"]["tried"] += len(batch)
        if not todo:
            self._enter(job, "hunter")
        return True

    def _phase_hunter(self, job: dict) -> bool:
        cfg = search_settings.load()
        hconf, key = emailfind.settings(cfg)["hunter"], hunter_api.api_key()
        results = job["emails"]["results"]
        rest = [r for r in results.values() if not r["pick"]]
        still = job["target"] - sum(1 for r in results.values() if r["pick"])
        used_any = False
        if hconf["enabled"] and key and rest and still > 0:
            state = emailfind.load_state()
            month = hunter_api.month_key()
            if state["hunter"].get("month") != month:
                state["hunter"] = {"month": month, "used": 0}
            client = hunter_api.Hunter(key)
            try:
                budget = min(hconf["monthly_cap"] - state["hunter"]["used"],
                             client.searches_left() - hconf["keep_in_reserve"])
            except hunter_api.HunterError as e:
                log.warning("Hunter skipped: %s", e)
                budget = 0
            started = time.monotonic()
            for r in rest[: max(0, min(budget, still))]:
                if time.monotonic() - started > 30:
                    break
                root = crawl.registrable(domain(r["lead"]["Website"]))
                try:
                    found = client.domain_search(root)
                except hunter_api.HunterError as e:
                    log.warning("Hunter stopped: %s", e)
                    break
                used_any = True
                state["hunter"]["used"] += 1
                job["emails"]["hunter_used"] += 1
                emailfind.save_state(state)
                if pick := emailfind._hunter_pick(found, root, hconf["min_confidence"]):
                    r.update(pick=list(pick), via="Hunter")
        self._enter(job, "write_emails")
        return used_any

    def _phase_write_emails(self, job: dict) -> bool:
        today = dt.date.today()
        results = job["emails"]["results"]
        found = [r for r in results.values() if r["pick"]][: job["target"]]
        written: set = set()
        if found:
            batch = [{"lead": r["lead"], "pick": tuple(r["pick"]), "via": r["via"]} for r in found]
            written = self.store.edit(lambda wb: emailfind._write(wb, batch, today))
        state = emailfind.load_state()
        for lead_id, r in results.items():
            prev = state["leads"].get(lead_id, {})
            state["leads"][lead_id] = {"tries": prev.get("tries", 0) + 1, "last": today.isoformat(),
                                       "result": "found" if lead_id in written else (r["error"] or "no email published")}
        emailfind.save_state(state)
        job["emails"]["found"] = [{"id": r["lead"]["ID"], "company": r["lead"]["Company"], "email": r["pick"][1],
                                   "via": r["via"]} for r in found if r["lead"]["ID"] in written]
        job["remaining"] = job["target"] - len(job["emails"]["found"])
        nxt = self._after_emails(job)
        self._enter(job, nxt, len(job["seeds"]["todo"]) if nxt == "seeds" else None)
        return bool(found)

    def _phase_seeds(self, job: dict) -> bool:
        cfg = search_settings.load()
        todo = job["seeds"]["todo"]
        batch = todo[:SITES_PER_STEP]
        crawl_cfg = self._crawl_cfg(cfg)
        with ThreadPoolExecutor(max(1, len(batch))) as pool:
            pages = list(pool.map(lambda s: crawl.fetch_page(s["url"], crawl_cfg), batch))
        known = known_companies() + pipeline._pending_as_known()
        seen, skip = set(job["seen"]), tuple(cfg["skip_domains"])
        checked = pipeline.load_state().get("checked_domains", {})
        recent = (dt.date.today() - dt.timedelta(days=REMEMBER_DAYS)).isoformat()
        del todo[: len(batch)]
        for seed, (html, final) in zip(batch, pages):
            page = final or seed["url"]
            if html and seed.get("profiles"):             # a list of member profiles: read a batch of them next
                profiles = seeds.profile_links(html, page, seed["profiles"])
                start = job["seed_offsets"].get(seed["url"], pipeline.load_state().get("seed_offsets", {}).get(seed["url"], 0))
                start = start if start < len(profiles) else 0
                chunk = profiles[start: start + PROFILES_PER_SEARCH]
                job["seed_offsets"][seed["url"]] = start + len(chunk)
                todo.extend({"url": p, "country": seed.get("country"), "skip": seed.get("skip", []), "first_only": True,
                             "parent": seed["url"]} for p in chunk)
                job["total"] = (job["total"] or 0) + len(chunk)
                job["seeds"]["used"].append({"url": seed["url"], "links": len(chunk), "error": "", "profiles": True})
                continue
            links = seeds.company_links(html, page, skip + tuple(seed.get("skip", [])), seed.get("first_only", False)) \
                if html else []
            for link in links:
                if sum(1 for r in job["candidates"] if r["status"] == "to_crawl") >= MAX_TO_CHECK:
                    break
                dom = crawl.registrable(domain(link["website"]))
                if checked.get(dom, "") >= recent:
                    job["skipped_checked"] = job.get("skipped_checked", 0) + 1
                    continue
                c = {"company": link["company"], "website": link["website"], "source_url": link["source_url"],
                     "country": "" if seed.get("country") in (None, "", "*") else seed["country"],
                     "name_from_domain": link["name_from_domain"]}
                reason = pipeline.precheck(c, known, seen, skip) or \
                    ("Indian company (likely a competitor)" if _indian(c) else "")
                job["candidates"].append({"candidate": c, "status": "rejected" if reason else "to_crawl",
                                          "reason": reason})
            if not seed.get("parent"):
                job["seeds"]["used"].append({"url": seed["url"], "links": len(links),
                                             "error": "" if html else "page not readable"})
        job["seen"] = sorted(seen)
        job["done"] += len(batch)
        if not todo:
            self._enter(job, "crawl", sum(1 for r in job["candidates"] if r["status"] == "to_crawl"))
        return True

    def _phase_check(self, job: dict) -> bool:
        """My-Claude answers: the checks done before reading each company's website."""
        cfg = search_settings.load()
        known = known_companies() + pipeline._pending_as_known()
        seen, skip = set(job["seen"]), tuple(cfg["skip_domains"])
        for r in job["candidates"]:
            if r["status"] == "new":
                reason = pipeline.precheck(r["candidate"], known, seen, skip) or \
                    ("Indian company (likely a competitor)" if _indian(r["candidate"]) else "")
                r.update(status="rejected" if reason else "to_crawl", reason=reason)
        job["seen"] = sorted(seen)
        self._enter(job, "crawl", sum(1 for r in job["candidates"] if r["status"] == "to_crawl"))
        return False

    def _phase_crawl(self, job: dict) -> bool:
        cfg = search_settings.load()
        qualified = sum(1 for r in job["candidates"] if r["status"] == "qualified")
        todo = [r for r in job["candidates"] if r["status"] == "to_crawl"][:SITES_PER_STEP]
        if not todo or qualified >= 2 * job["remaining"]:
            for r in job["candidates"]:
                if r["status"] == "to_crawl":
                    r.update(status="not checked", reason="enough good leads found before reaching it")
            self._enter(job, "write")
            return False
        entities, stamp = _sanction_entities()
        job["sanctions_lists"] = stamp
        ctx = _cluster_context(job["cluster"]["id"], cfg)
        known = known_companies() + pipeline._pending_as_known()
        crawl_cfg = self._crawl_cfg(cfg)

        def visit(r):
            c = r["candidate"]
            hints = [c.get(k) for k in ("email_source_url", "contact_source_url")]
            return crawl.Crawler(crawl_cfg).crawl(c["website"], hints)

        with ThreadPoolExecutor(len(todo)) as pool:
            sites = list(pool.map(visit, todo))
        today = dt.date.today()
        for r, site in zip(todo, sites):
            c = r["candidate"]
            if c.get("name_from_domain") and site.get("site_name"):
                c["company"] = site["site_name"]
            if not c.get("country") and site["ok"]:
                c["country"] = infer_country(site, c["website"])
            reason = ""
            if _blocked(c.get("country") or ""):
                reason = country_info(c["country"])["block"]
            elif _indian(c):
                reason = "Indian company (likely a competitor)"
            elif c.get("name_from_domain") and (dup := duplicate_of(c, known)):
                reason = dup
            else:
                reason = pipeline.sanctions_reason(c, entities)
            if reason:
                r.update(status="rejected", reason=reason)
                continue
            pipeline._qualify(r, site, ctx["cl"], cfg, ctx["names"], ctx["eu_excluded"], ctx["aliases"],
                              ctx["index"], ctx["keywords"], ctx["prod_rows"], today)
            r.get("site", {}).update(pages=site["pages"][:5])
        job["done"] += len(todo)
        return True

    def _phase_write(self, job: dict) -> bool:
        cfg = search_settings.load()
        today = dt.date.today()
        qualified = sorted((r for r in job["candidates"] if r["status"] == "qualified"), key=lambda r: -r["score"])
        chosen = qualified[: max(0, job["remaining"])]
        for r in qualified[len(chosen):]:
            r.update(status="extra", reason="over the daily target")
        if chosen:
            rows = [r["row"] for r in chosen]
            for row, r in zip(rows, chosen):
                if job["mode"] == "crawler":
                    row["Notes"] = row["Notes"] + f" Found in directory: {r['candidate'].get('source_url')}."
                elif job["mode"] == "claude":
                    row["Notes"] = row["Notes"] + " Found by Claude (pasted into the dashboard), checked by the crawler."
            added = dict((row["Company"], lead_id) for lead_id, row in self.store.edit(lambda wb: append_leads(wb, rows)))
            for r in chosen:
                r["id"] = added.get(r["row"]["Company"])
                r["status"] = "added" if r["id"] else "skipped (already on file)"
        self._finish(job, cfg, today, chosen)
        return True

    def _phase_finish(self, job: dict) -> bool:
        self._finish(job, search_settings.load(), dt.date.today(), [])
        return True

    def _finish(self, job: dict, cfg: dict, today: dt.date, chosen: list) -> None:
        results = job["candidates"]
        added = [r for r in chosen if r.get("status") == "added"]
        rejected = Counter(re.split(r"\s*\(| '|:", r["reason"])[0] for r in results if r["status"] == "rejected")
        run_file = None
        if results:
            run_file = f"search-{job['id']}-{job['cluster']['id']}.json"
            try:
                storage.write_text(paths.RUNS / run_file, json.dumps(
                    {"date": today.isoformat(), "mode": job["mode"], "cluster": job["cluster"]["id"],
                     "seeds": job["seeds"]["used"], "sanctions_lists": job.get("sanctions_lists"), "results": results},
                    ensure_ascii=False, indent=1, default=str))
            except Exception as e:  # noqa: BLE001
                log.warning("Couldn't save the run file: %s", e)
        emails = job["emails"]
        summary = {
            "date": today.isoformat(), "finished": _now(), "mode": job["mode"],
            "cluster": job["cluster"] if job["mode"] != "emails" else None, "markets": job["markets"],
            "dry_run": False, "candidates": len(results),
            "qualified": sum(1 for r in results if r["status"] in ("qualified", "added", "extra")),
            "added": len(added), "parked": 0, "rejected": dict(rejected.most_common()), "run_file": run_file,
            "emails_found": len(emails["found"]), "emails_tried": emails["tried"], "email_leads": emails["found"],
            "leads": [{"id": r.get("id"), "company": r["row"]["Company"], "country": r["row"]["Country"],
                       "email": r["row"]["Primary email"], "products": r["row"]["Recommended products"],
                       "score": r["score"]} for r in chosen],
        }
        state = pipeline.load_state()
        state.update(last_run=today.isoformat(), last_result=summary)
        if job["mode"] in ("crawler", "claude") and results:
            state["last_cluster"] = job["cluster"]["id"]
        used = state.setdefault("seed_last_used", {})
        for s in job["seeds"]["used"]:
            used[s["url"]] = today.isoformat()
        state.setdefault("seed_offsets", {}).update(job.get("seed_offsets", {}))
        if job["mode"] == "crawler":       # companies checked now aren't read again by the next searches
            keep = (today - dt.timedelta(days=REMEMBER_DAYS)).isoformat()
            checked = {d: day for d, day in state.get("checked_domains", {}).items() if day >= keep}
            for r in results:
                if r["status"] != "not checked":
                    checked[crawl.registrable(domain(r["candidate"].get("website")))] = today.isoformat()
            state["checked_domains"] = checked
        pipeline.save_state(state)
        pipeline._append_history({
            "date": today.isoformat(), "cluster": job["cluster"]["id"] if results else "",
            "markets": ";".join(job["markets"]), "file": run_file or "", "leads": len(added),
            **{p: sum(priority_from(r["score"]) == p for r in added) for p in "ABC"},
            "named_contact": sum(1 for r in added if r["candidate"].get("contact_name")),
            "named_email": sum(1 for r in added if r["row"]["Email type"] == "Named person"),
            "generic_only": sum(1 for r in added if r["row"]["Email type"] != "Named person"), "no_email": 0,
            "rejected": sum(rejected.values()), "emails_found": len(emails["found"])})
        job.update(status="done", summary=summary, note=None)
        self._enter(job, "done")
        log.info("Search done (%s): %d emails found, %d companies checked, %d added", job["mode"],
                 len(emails["found"]), len(results), len(added))
