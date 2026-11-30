"""First step of every lead search: find emails for companies already on file that have none.

The dashboard only shows companies with an email, so each one found here is a lead ready to contact today, and it
counts toward the daily target before any new companies are searched. For each company (best fit first, a few
tries at most, a week apart):

  1. its own website, crawled a little deeper than for new leads
  2. if the site was readable but showed no email: one web search by headless Claude for pages that publish it.
     The crawler then opens each page itself and keeps the email only if it really is on the company's own site.
  3. if still nothing (or the site refuses bots): Hunter domain search, inside the free plan's monthly budget

Every email must be on the company's domain, not an HR/privacy/no-reply inbox, and its domain must receive mail.
Attempts are recorded in data/runs/email-finder.json.
"""
from __future__ import annotations

import datetime as dt
import json
import logging
import os
import subprocess
import sys
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Callable, Optional

from .. import paths
from ..fileutil import write_text_atomic
from ..integrations import hunter as hunter_api
from ..workbook import EMAIL_ADDED, SHEET, MasterWorkbook, WorkbookLocked, headers, log_activity
from . import crawl, discover, rules
from .leadrun import FREEMAIL, country_info, domain

log = logging.getLogger(__name__)

STATE_FILE = paths.RUNS / "email-finder.json"
SUPPRESSED = {"Bounced", "Unsubscribed", "Do not email", "Replied - not interested"}
DEFAULTS = {"enabled": True, "max_per_run": 30, "max_tries": 3, "retry_days": 7, "max_pages_per_site": 12,
            "web_search": True, "web_search_batch": 15, "web_search_timeout_minutes": 20,
            "hunter": {"enabled": True, "monthly_cap": 25, "keep_in_reserve": 10, "min_confidence": 70}}

Progress = Callable[[str, Optional[int], Optional[int]], None]

WEB_BRIEF = """Research-only task for Sheetal Aromatics, a B2B raw-material exporter from India.
Do NOT send emails, submit forms, log in or contact anyone. Use ONLY normal web search and the companies' own public
websites. NOT allowed: Hunter, Apollo, RocketReach, ZoomInfo or any paid/registered data tool; LinkedIn; directories.

For each company below, find a business email address that the company publishes ON ITS OWN WEBSITE (contact page,
imprint, footer, about page, a product PDF on its own domain...), and the exact URL of that page.
Prefer purchasing / procurement / sourcing inboxes, then a named person in buying, then info@ / contact@.
Never guess or construct an address. If you can't find one published on the company's own site, leave it empty.

Companies:
{companies}

Return ONLY a JSON array (no other text), one object per company you found an email for:
[{{"website": "the website exactly as given", "email": "", "page_url": "https://..."}}]"""


# --------------------------------------------------------------------------- settings and state
def settings(cfg: dict) -> dict:
    conf = {**DEFAULTS, **cfg.get("email_finder", {})}
    conf["hunter"] = {**DEFAULTS["hunter"], **cfg.get("email_finder", {}).get("hunter", {})}
    return conf


def load_state() -> dict:
    try:
        state = json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        state = {}
    state.setdefault("leads", {})
    state.setdefault("hunter", {})
    state.setdefault("pending", [])       # found while Excel held the workbook: written on the next run
    return state


def save_state(state: dict) -> None:
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    write_text_atomic(STATE_FILE, json.dumps(state, indent=1, ensure_ascii=False, default=str))


# --------------------------------------------------------------------------- who needs an email
def needs_email(lead: dict) -> bool:
    """A company on file with no email that could be emailed once we find one."""
    if not lead.get("ID") or lead.get("Primary email") or not lead.get("Website"):
        return False
    if (lead.get("Send status") or "Not sent") in SUPPRESSED or lead.get("OK to cold email") == "No":
        return False
    if country_info(lead.get("Country")).get("block") or domain(lead.get("Website")).endswith(rules.BLOCKED_TLDS):
        return False
    return True


def queue(rows: list[dict], conf: dict, state: dict, today: dt.date) -> list[dict]:
    """Companies to try now, best first: fewest tries, best fit, oldest."""
    out = []
    waiting = {p["lead"]["ID"] for p in state.get("pending", [])}
    for lead in rows:
        if not needs_email(lead) or lead["ID"] in waiting:
            continue
        tried = state["leads"].get(lead.get("ID"), {})
        if tried.get("tries", 0) >= conf["max_tries"]:
            continue
        last = tried.get("last")
        if last and (today - dt.date.fromisoformat(last)).days < conf["retry_days"]:
            continue
        out.append(lead)
    def fit(r: dict) -> float:
        try:
            return -float(r.get("Fit (1-5)") or 0)
        except (TypeError, ValueError):
            return 0.0
    out.sort(key=lambda r: (state["leads"].get(r.get("ID"), {}).get("tries", 0), fit(r), str(r.get("ID"))))
    return out


def overview(rows: list[dict], cfg: dict) -> dict:
    """For the dashboard: how many companies still need an email."""
    conf, state, today = settings(cfg), load_state(), dt.date.today()
    missing = [r for r in rows if needs_email(r)]
    gave_up = [r for r in missing if state["leads"].get(r.get("ID"), {}).get("tries", 0) >= conf["max_tries"]]
    hunter = state["hunter"]
    return {"enabled": conf["enabled"], "missing": len(missing), "gave_up": len(gave_up), "max_tries": conf["max_tries"],
            "waiting": len(queue(rows, conf, state, today)),
            "found_total": sum(1 for v in state["leads"].values() if v.get("result") == "found"),
            "hunter": {"enabled": conf["hunter"]["enabled"] and bool(hunter_api.api_key()),
                       "used": hunter.get("used", 0) if hunter.get("month") == hunter_api.month_key() else 0,
                       "cap": conf["hunter"]["monthly_cap"]}}


# --------------------------------------------------------------------------- the three sources
def _pick(site: dict, lead: dict) -> tuple[int, str, str, list] | None:
    usable = rules.usable_emails(site, requested=lead.get("Website"))
    if not usable:
        return None
    rank, email, page = usable[0]
    return rank, email, page, [e for _, e, _ in usable[1:6]]


def _web_search(batch: list[dict], conf: dict) -> list[dict]:
    """One headless Claude Code run for a batch of companies. Returns [{website, email, page_url}] (unverified)."""
    companies = "\n".join(f"- {r['Company']} | {r['Website']} | {r.get('Country') or ''}" for r in batch)
    env = {k: v for k, v in os.environ.items() if k not in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN")}
    cmd = [discover.claude_bin(), "-p", "--output-format", "json", "--no-session-persistence",
           "--allowedTools", "WebSearch", "WebFetch"]
    with tempfile.TemporaryDirectory(prefix="email-find-") as cwd:
        try:
            proc = subprocess.run(cmd, input=WEB_BRIEF.format(companies=companies), capture_output=True, text=True,
                                  encoding="utf-8", cwd=cwd, env=env, timeout=conf["web_search_timeout_minutes"] * 60,
                                  creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0)
        except subprocess.TimeoutExpired:
            log.warning("Email web search timed out")
            return []
    try:
        out = json.loads(proc.stdout)
    except json.JSONDecodeError:
        log.warning("Email web search returned no JSON (exit %s)", proc.returncode)
        return []
    if out.get("is_error"):
        log.warning("Email web search failed: %s", str(out.get("result"))[:200])
        return []
    return discover.extract_json_array(out.get("result") or "")


def _hunter_pick(found: list[dict], root: str, min_confidence: int) -> tuple[int, str, str, list] | None:
    """Best Hunter email on the company's domain that Hunter saw published, with the same inbox rules."""
    ok = []
    for e in found:
        email = e["email"]
        if (not e["sources"] or e["confidence"] < min_confidence or e.get("verification") == "invalid"
                or FREEMAIL.search(email) or not rules.on_company_domain(email, root)):
            continue
        rank = rules.email_rank(email)
        if rank is not None and rules.has_mx(domain(email)):
            own = [u for u in e["sources"] if rules.on_company_domain(domain(u), root)]   # a page on their site first
            ok.append((rank, -e["confidence"], email, (own or e["sources"])[0]))
    if not ok:
        return None
    ok.sort()
    rank, _, email, page = ok[0]
    return rank, email, page, [x[2] for x in ok[1:6]]


# --------------------------------------------------------------------------- the run
def find(store: MasterWorkbook, rows: list[dict], cfg: dict, *, limit: int, dry_run: bool = False,
         progress: Progress | None = None) -> dict:
    """Tries to find emails for up to `limit` companies on file. Writes them to the workbook. Returns a summary."""
    say = progress or (lambda *_: None)
    conf = settings(cfg)
    summary = {"tried": 0, "found": 0, "leads": [], "hunter_used": 0, "error": None}
    if not conf["enabled"] or limit <= 0:
        return summary
    today = dt.date.today()
    state = load_state()
    written = _write_pending(store, state, today) if not dry_run else []
    summary["found"] = len(written)
    summary["leads"] = written
    limit -= len(written)
    todo = queue(rows, conf, state, today)[: min(max(limit, 0) * 3, conf["max_per_run"])]
    if not todo:
        return summary
    summary["tried"] = len(todo)
    crawl_cfg = {**cfg["crawl"], "max_pages_per_site": conf["max_pages_per_site"]}
    results: dict[str, dict] = {}

    # 1. the company's own website
    counter, lock = {"done": 0}, threading.Lock()
    say(f"Finding emails for companies on file (0/{len(todo)})", 0, len(todo))

    def visit(lead: dict) -> tuple[dict, dict]:
        hint = lead.get("Email found on") if str(lead.get("Email found on") or "").startswith("http") else None
        site = crawl.Crawler(crawl_cfg).crawl(lead["Website"], [hint])
        with lock:
            counter["done"] += 1
            done = counter["done"]
        say(f"Finding emails for companies on file ({done}/{len(todo)})", done, len(todo))
        return lead, site

    with ThreadPoolExecutor(cfg["crawl"]["parallel_sites"]) as pool:
        sites = list(pool.map(visit, todo))
    for lead, site in sites:
        pick = _pick(site, lead) if site["ok"] else None
        results[lead["ID"]] = {"lead": lead, "site": site, "pick": pick, "via": "website" if pick else None}

    # 2. web search for readable sites that showed no email; the crawler verifies every answer itself
    readable = [r for r in results.values() if not r["pick"] and r["site"]["ok"]]
    if conf["web_search"] and readable and not dry_run:
        say(f"Searching the web for {len(readable)} companies' published emails", None, None)
        batch = readable[: conf["web_search_batch"]]
        answers = _web_search([r["lead"] for r in batch], conf)
        by_site = {domain(r["lead"]["Website"]): r for r in batch}
        for a in answers:
            r = by_site.get(domain(a.get("website")))
            page = str(a.get("page_url") or "")
            if not r or r["pick"] or not page.startswith("http"):
                continue
            site = crawl.Crawler({**crawl_cfg, "max_pages_per_site": 3}).crawl(r["lead"]["Website"], [page])
            if site["ok"] and (pick := _pick(site, r["lead"])):
                r.update(pick=pick, via="web search")

    # 3. Hunter, inside the free budget
    hconf, key = conf["hunter"], hunter_api.api_key()
    rest = [r for r in results.values() if not r["pick"]]
    still_needed = limit - sum(1 for r in results.values() if r["pick"])
    if hconf["enabled"] and still_needed > 0 and key and rest and not dry_run:
        month = hunter_api.month_key(today)
        if state["hunter"].get("month") != month:
            state["hunter"] = {"month": month, "used": 0}
        client = hunter_api.Hunter(key)
        try:
            budget = min(hconf["monthly_cap"] - state["hunter"]["used"], client.searches_left() - hconf["keep_in_reserve"])
        except hunter_api.HunterError as e:
            log.warning("Hunter skipped: %s", e)
            budget = 0
        for r in rest[: max(0, min(budget, still_needed))]:
            say("Checking Hunter for companies whose site shows no email", None, None)
            try:
                found = client.domain_search(domain(r["lead"]["Website"]))
            except hunter_api.HunterError as e:
                log.warning("Hunter stopped: %s", e)
                break
            state["hunter"]["used"] += 1
            summary["hunter_used"] += 1
            root = r["site"].get("root") or crawl.registrable(domain(r["lead"]["Website"]))
            if pick := _hunter_pick(found, root, hconf["min_confidence"]):
                r.update(pick=pick, via="Hunter")

    # write what was found (up to the day's need; extras are simply found again next time), record every attempt
    found = [r for r in results.values() if r["pick"]]
    for extra in found[limit:]:
        results.pop(extra["lead"]["ID"])
    found = found[:limit]
    parked = False
    if found and not dry_run:
        say(f"Adding {len(found)} found emails to the workbook", None, None)
        try:
            store.edit(lambda wb: _write(wb, found, today))
        except WorkbookLocked:
            log.warning("Workbook open in Excel: %d found emails kept and added on the next run", len(found))
            summary["error"] = "The workbook was open in Excel; found emails will be added on the next search."
            state["pending"] += [{"lead": {k: f["lead"].get(k) for k in LEAD_KEYS}, "pick": list(f["pick"]),
                                  "via": f["via"]} for f in found]
            parked = True
    if not dry_run:
        for lead_id, r in results.items():
            prev = state["leads"].get(lead_id, {})
            state["leads"][lead_id] = {"tries": prev.get("tries", 0) + 1, "last": today.isoformat(),
                                       "result": "found" if r["pick"] else (r["site"]["error"] or "no email published")}
        save_state(state)
    if not parked:
        summary["found"] += len(found)
        summary["leads"] += [{"id": r["lead"]["ID"], "company": r["lead"]["Company"], "email": r["pick"][1],
                              "via": r["via"]} for r in found]
    log.info("Email finder: %d companies tried, %d emails found (%d Hunter searches)",
             summary["tried"], summary["found"], summary["hunter_used"])
    return summary


LEAD_KEYS = ("ID", "Company", "Website", "Country", "Channel", "OK to cold email")


def _write_pending(store: MasterWorkbook, state: dict, today: dt.date) -> list[dict]:
    """Writes emails found on an earlier run while Excel held the workbook."""
    pending = state.get("pending") or []
    if not pending:
        return []
    found = [{"lead": p["lead"], "pick": tuple(p["pick"]), "via": p["via"]} for p in pending]
    try:
        store.edit(lambda wb: _write(wb, found, today))
    except WorkbookLocked:
        return []
    state["pending"] = []
    save_state(state)
    return [{"id": f["lead"]["ID"], "company": f["lead"]["Company"], "email": f["pick"][1], "via": f["via"]} for f in found]


def _write(wb, found: list[dict], today: dt.date) -> None:
    from ..workbook import ensure_schema
    ensure_schema(wb)
    ws = wb[SHEET]
    col = headers(ws)
    row_of = {ws.cell(r, col["ID"]).value: r for r in range(2, ws.max_row + 1) if ws.cell(r, col["ID"]).value}
    for f in found:
        lead = f["lead"]
        r = row_of.get(lead["ID"])
        if r is None or ws.cell(r, col["Primary email"]).value:       # deleted, or someone added one meanwhile
            continue
        rank, email, page, others = f["pick"]
        info = country_info(lead.get("Country"))
        if lead.get("Channel") == "Email (consent request)" or info.get("channel") == "Email (consent request)":
            action = "Ready to email: consent request only"
        elif (lead.get("OK to cold email") or info.get("ok")) == "Yes":
            action = "Ready to email"
        else:
            action = "Check country email rule first"
        values = {"Primary email": email,
                  "Email type": "Named person" if rank in rules.PERSON_RANKS else "Role / generic",
                  "Mail server check": "OK", "Other emails found": ", ".join(others) or None, "Email found on": page,
                  "Website check": "emails found" if f["via"] != "Hunter" else "found via Hunter",
                  "Next action": action, EMAIL_ADDED: today}
        for name, value in values.items():
            if name in col:
                ws.cell(r, col[name]).value = value
        ws.cell(r, col[EMAIL_ADDED]).number_format = "dd-mmm-yyyy"
        if "Notes" in col:
            note = f"Email found {today.isoformat()} via {f['via']}."
            old = ws.cell(r, col["Notes"]).value
            ws.cell(r, col["Notes"]).value = f"{old} {note}" if old else note
        log_activity(wb, lead["ID"], lead.get("Company"), "Email found", f"{email} · via {f['via']} · {page}")
