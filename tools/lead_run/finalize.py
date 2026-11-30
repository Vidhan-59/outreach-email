"""Checks researched leads and writes the review workbook. Free: no paid APIs, no email verification services.

Usage:
  python tools/lead_run/finalize.py <cluster-slug> <leads.json> [--out data/leads-<slug>-<date>.xlsx] [--date YYYY-MM-DD]
  python tools/lead_run/finalize.py --known "United States,UAE"     # companies already on file for those markets

What it does, in order:
  1. validates every lead (Source_URL, evidence, buyer type, country, score) and rejects the ones that fail
  2. blocks Germany, Canada and sanctioned countries; flags EU/UK (and other) leads in Notes
  3. removes duplicates: Mailing List + every data/pilot-*.xlsx and data/leads-*.xlsx + within this run
  4. MX-checks every email domain (free DNS lookup; no Hunter or other verification service)
  5. screens companies and contact names against the OFAC SDN (+aliases) and UN consolidated lists
  6. refuses opening lines that claim things Sheetal hasn't confirmed (manufacturing, GMP, FCC, Halal...)
  7. scores (1-100 -> Priority A/B/C and Fit 1-5), writes the workbook in Mailing List column order
     plus pilot columns, a Rejected sheet, an HS codes sheet and a Summary sheet
  8. writes IDs and check results back into the JSON and appends data/runs/run-log.csv
"""
import argparse
import csv
import os
import datetime as dt
import json
import re
import subprocess
import sys
import time
import urllib.request
import xml.etree.ElementTree as ET
from collections import Counter
from difflib import SequenceMatcher
from pathlib import Path

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Font, PatternFill

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import CACHE, DATA, MASTER, RUNS, ROOT, cluster_products, country_info, domain, find_cluster, norm_name, products  # noqa: E402

CAPS = {"fit": 30, "evidence": 25, "size": 15, "contact": 15, "market": 15}
EXTRA = ["Cluster_ID", "HS_Code", "Demand_Evidence", "Evidence level", "Lead_Score", "Priority", "Score breakdown",
         "Contact name", "Designation", "Contact source URL", "Pattern email (UNVERIFIED)", "Source_URL",
         "Other sources", "Sanctions check", "Date_Added"]
FREEMAIL = re.compile(r"@(gmail|yahoo|hotmail|outlook|live|icloud|aol|gmx|proton|protonmail|yandex|mail|zoho|rediffmail)\.", re.I)
GENERIC_LOCAL = re.compile(r"^(info|sales|contact|contacto|office|admin|hello|enquir|inquir|purchas|procure|compras|buying|"
                           r"customer|service|support|web|mail|general|export|import|orders?|marketing|team|reception)", re.I)
# Claims Sheetal has not confirmed. The email templates only support: supplier & exporter since 2005, Ahmedabad,
# IEC 0805014608, exports to 5+ countries, COA + SDS provided, quotes against the buyer's spec, sample -> trial -> regular
# orders, EXW/FOB/CIF terms.
BANNED = re.compile(r"\bwe (manufacture|make|produce|distil|synthesi[sz]e)\b|\bwe(?:'ve| have) (made|manufactured|produced)\b|"
                    r"\bour (own )?(plant|factory|facility|facilities|production|manufacturing)\b|"
                    r"\b(indian|ahmedabad)[- ](made|manufacturer|producer|plant)\b|\b(made|produced) in ahmedabad\b|"
                    r"\bGMP\b|\bFCC\b|\bUSP\b|\bfood[- ]grade\b|\bhalal\b|\bkosher\b|\borganic\b|\bcertified\b", re.I)


# ----------------------------------------------------------------------------- known companies (dedupe)
def known_companies(exclude=None):
    """[(name, domain, email_domain, country, source)] from the Mailing List and earlier pilot/lead files."""
    out = []
    files = [MASTER] + sorted(DATA.glob("pilot-*.xlsx")) + sorted(DATA.glob("leads-*.xlsx"))
    for f in files:
        if exclude and f.resolve() == Path(exclude).resolve():
            continue
        wb = load_workbook(f, read_only=True, data_only=True)
        ws = wb["Mailing List"] if "Mailing List" in wb.sheetnames else wb.worksheets[0]
        rows = ws.iter_rows(values_only=True)
        head = list(next(rows))
        if "Company" not in head:
            wb.close()
            continue
        ix = {k: head.index(k) for k in ("Company", "Website", "Primary email", "Country") if k in head}
        for r in rows:
            if not r or not r[ix["Company"]]:
                continue
            em = r[ix["Primary email"]] if "Primary email" in ix else None
            out.append((str(r[ix["Company"]]), domain(r[ix["Website"]]) if "Website" in ix else "",
                        domain(em) if em and not FREEMAIL.search(str(em)) else "",
                        r[ix["Country"]] if "Country" in ix else "", f.name))
        wb.close()
    return out


def duplicate_of(lead, known):
    d, n = domain(lead.get("website")), norm_name(lead["company"])
    for name, kd, ked, _, src in known:
        if d and d in (kd, ked):
            return f"same website/email domain as '{name}' in {src}"
        kn = norm_name(name)
        if n and kn and (n == kn or (len(n) > 6 and SequenceMatcher(None, n, kn).ratio() >= 0.92)):
            return f"same company name as '{name}' in {src}"
    return None


# ----------------------------------------------------------------------------- MX check (free DNS)
_mx = {}


def mx_ok(dom):
    if not dom:
        return ""
    if dom not in _mx:
        try:
            out = subprocess.run(["nslookup", "-type=mx", dom], capture_output=True, text=True, timeout=30).stdout
            _mx[dom] = "OK" if "mail exchanger" in out.lower() else "no MX found"
        except Exception:  # noqa: BLE001
            _mx[dom] = "MX check failed"
    return _mx[dom]


# ----------------------------------------------------------------------------- sanctions (free public lists)
SANCTION_URLS = {
    "sdn.csv": "https://sanctionslistservice.ofac.treas.gov/api/PublicationPreview/exports/SDN.CSV",
    "alt.csv": "https://sanctionslistservice.ofac.treas.gov/api/PublicationPreview/exports/ALT.CSV",
    "un.xml": "https://scsanctions.un.org/resources/xml/en/consolidated.xml",
}


def sanctions_lists():
    d = CACHE / "sanctions"
    d.mkdir(parents=True, exist_ok=True)
    for name, url in SANCTION_URLS.items():
        f = d / name
        if not f.exists() or time.time() - f.stat().st_mtime > 86400:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (lead-run sanctions screen)"})
            try:
                with urllib.request.urlopen(req, timeout=180) as r:
                    data = r.read()
                tmp = f.with_name(f.name + ".tmp")
                tmp.write_bytes(data)
                os.replace(tmp, f)
            except (OSError, ValueError) as e:
                if not f.exists():
                    raise
                age = (time.time() - f.stat().st_mtime) / 86400
                print(f"WARNING: couldn't refresh {name} ({e}); using the cached copy from {age:.0f} day(s) ago")
    ents, people = [], []
    for r in csv.reader(open(d / "sdn.csv", encoding="latin-1")):
        if len(r) > 2:
            (people if r[2].strip().lower() == "individual" else ents).append(("OFAC SDN", r[1]))
    for r in csv.reader(open(d / "alt.csv", encoding="latin-1")):
        if len(r) > 3:
            ents.append(("OFAC alias", r[3]))
    root = ET.parse(d / "un.xml").getroot()
    for e in root.iter("ENTITY"):
        ents.append(("UN", e.findtext("FIRST_NAME") or ""))
        ents += [("UN alias", a.text or "") for a in e.iter("ALIAS_NAME")]
    for p in root.iter("INDIVIDUAL"):
        people.append(("UN", " ".join(filter(None, (p.findtext(t) for t in ("FIRST_NAME", "SECOND_NAME", "THIRD_NAME"))))))
    stamp = dt.datetime.fromtimestamp((d / "sdn.csv").stat().st_mtime).date().isoformat()
    return [(s, raw, norm_name(raw)) for s, raw in ents if norm_name(raw)], \
           [(s, raw, norm_name(raw)) for s, raw in people if norm_name(raw)], stamp


def sanction_hits(name, pool, thr):
    n = norm_name(name)
    if len(n) < 4:
        return []
    nt = set(n.split())
    return [f"{s}: {raw}" for s, raw, rn in pool
            if rn == n or (len(nt) >= 2 and nt <= set(rn.split())) or SequenceMatcher(None, n, rn).ratio() >= thr][:5]


# ----------------------------------------------------------------------------- scoring
def parse_breakdown(b):
    if isinstance(b, dict):
        return {k: int(b.get(k, 0)) for k in CAPS}
    found = dict(re.findall(r"(fit|evidence|size|contact|market)\D{0,3}(\d+)", str(b or "").lower()))
    return {k: int(found.get(k, 0)) for k in CAPS}


def fit_from(score):
    return 5 if score >= 80 else 4 if score >= 65 else 3 if score >= 50 else 2


def priority_from(score):
    return "A" if score >= 75 else "B" if score >= 50 else "C"


# ----------------------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("cluster", nargs="?")
    ap.add_argument("leads", nargs="?")
    ap.add_argument("--out")
    ap.add_argument("--date", default=dt.date.today().isoformat())
    ap.add_argument("--known", help="comma-separated markets: print companies already on file there, then exit")
    a = ap.parse_args()

    if a.known:
        wanted = {country_info(m)["name"].lower() for m in a.known.split(",")}
        rows = [k for k in known_companies() if str(k[3] or "").lower() in wanted]
        print(f"{len(rows)} companies already on file for {', '.join(sorted(wanted))} (skip these):")
        for name, d, _, country, src in rows:
            print(f"  {name} | {d} | {country} | {src}")
        return
    if not (a.cluster and a.leads):
        ap.error("cluster and leads.json are required")

    cl = find_cluster(a.cluster)
    prod_rows = products()
    cl_products = cluster_products(cl)
    aliases = {k.lower(): v for k, v in cl.get("aliases", {}).items()}
    date = dt.date.fromisoformat(a.date)
    out = Path(a.out) if a.out else DATA / f"leads-{cl['slug']}-{date.isoformat()}.xlsx"
    src = Path(a.leads)
    leads = json.loads(src.read_text(encoding="utf-8"))

    known = known_companies(exclude=out)
    ents, people, sanc_date = sanctions_lists()
    master = load_workbook(MASTER, read_only=True, data_only=True)
    ML_COLS = [c.value for c in next(master["Mailing List"].iter_rows(max_row=1))]
    master.close()

    kept, rejected, claim_errors, seen = [], [], [], []
    for lead in leads:
        name = (lead.get("company") or "").strip()
        reasons = []
        for field in ("company", "website", "country", "source_url", "demand_evidence", "buyer_type"):
            if not str(lead.get(field) or "").strip():
                reasons.append(f"missing {field}")
        info = country_info(lead.get("country"))
        if info.get("block"):
            reasons.append(info["block"])
        bd = parse_breakdown(lead.get("score_breakdown"))
        over = [k for k, v in bd.items() if v > CAPS[k]]
        if over:
            reasons.append(f"score part over its cap: {over}")
        score = sum(bd.values()) if any(bd.values()) else int(lead.get("score") or 0)
        if score < 35:
            reasons.append(f"score {score} below 35")
        if not reasons:
            dup = duplicate_of(lead, known) or next((f"duplicate within this run of '{s['company']}'" for s in seen
                                                     if duplicate_of(lead, [(s["company"], domain(s.get("website")), "", "", "this run")])), None)
            if dup:
                reasons.append(dup)
        if not reasons:
            hits = sanction_hits(name, ents, 0.9) + (sanction_hits(lead.get("contact_name") or "", people, 0.95) if lead.get("contact_name") else [])
            if hits:
                reasons.append("POSSIBLE SANCTIONS MATCH: " + "; ".join(hits))
        if reasons:
            lead["rejected_reason"] = "; ".join(reasons)
            rejected.append((name, lead.get("country"), lead["rejected_reason"], lead.get("source_url")))
            continue
        lead.pop("rejected_reason", None)
        if BANNED.search(lead.get("opening_line") or ""):
            claim_errors.append(f"{name}: {lead['opening_line']}")
        lead["score"], lead["_bd"], lead["_info"] = score, bd, info
        lead["sanctions"] = f"No match (OFAC SDN + aliases, UN consolidated; lists of {sanc_date})"
        seen.append(lead)
        kept.append(lead)

    if claim_errors:
        print("REFUSED: these opening lines claim things Sheetal hasn't confirmed (manufacturing, GMP, FCC, Halal, organic,"
              " certifications...). Rewrite them to 'supply'/'source' wording and run again:")
        for e in claim_errors:
            print("  -", e)
        sys.exit(2)

    # IDs: keep existing ones, number the rest after the highest used for this cluster/date.
    prefix = f"{cl['id']}-{date.strftime('%Y%m%d')}-"
    used = [int(l["id"].rsplit("-", 1)[1]) for l in kept if str(l.get("id", "")).startswith(prefix)]
    nxt = max(used, default=0)
    kept.sort(key=lambda l: (l["_info"]["name"], -l["score"], l["company"]))
    for l in kept:
        if not l.get("id"):
            nxt += 1
            l["id"] = f"{prefix}{nxt:02d}"

    def canon(p):
        p = p.strip()
        for n in prod_rows:
            if p.lower() == n.lower():
                return n
        return aliases.get(p.lower(), p)

    wb = Workbook()
    ws = wb.active
    ws.title = "Leads"
    ws.append(ML_COLS + EXTRA)
    warn_products = set()
    stats = Counter()
    for l in kept:
        info = l["_info"]
        prods = [canon(p) for p in (l.get("products_matched") if isinstance(l.get("products_matched"), list)
                                    else str(l.get("products_matched") or "").split(",")) if p.strip()]
        warn_products |= {p for p in prods if p not in prod_rows}
        prods = [p for p in prods if p in prod_rows]
        hs = sorted({cl.get("hs", {}).get(p) for p in prods if cl.get("hs", {}).get(p)})
        email = (l.get("business_email") or "").strip()
        status = (l.get("email_status") or "").upper()
        mx = mx_ok(domain(email)) if email else ""
        if l.get("pattern_email"):
            l["pattern_mx"] = mx_ok(domain(l["pattern_email"]))
        primary = email if email and status in ("VERIFIED_ON_SITE", "GENERIC") and mx == "OK" and not FREEMAIL.search(email) else ""
        generic = bool(primary) and (status == "GENERIC" or GENERIC_LOCAL.match(primary.split("@")[0]))
        named = bool((l.get("contact_name") or "").strip())
        stats["named"] += named
        stats["named_email"] += bool(primary) and not generic
        stats["generic_only"] += bool(primary) and generic
        stats["no_email"] += not primary
        score, bd = l["score"], l["_bd"]
        pri = priority_from(score)
        stats[(info["name"], pri)] += 1
        notes = []
        if named:
            notes.append(f"Contact: {l['contact_name']}" + (f", {l['designation']}" if l.get("designation") else "") + ".")
        if info.get("flag"):
            notes.append(info["flag"])
        if info.get("unknown"):
            notes.append("No country email rule on file: check before emailing.")
        if email and not primary:
            notes.append(f"Email {email} not used as Primary ({'mail server check: ' + mx if mx != 'OK' else 'status ' + (status or 'unknown')}).")
        if l.get("pattern_email"):
            notes.append("Pattern email is a guess: do not use until verified.")
        if l.get("notes"):
            notes.append(str(l["notes"]).strip())
        if not primary:
            nxt_action = "Find buyer contact (no usable email published): phone / contact form"
        elif info.get("ok") == "Check" or info.get("unknown"):
            nxt_action = "Check country email rule first"
        else:
            nxt_action = "Ready to email (review first)"
        dist = "distributor" in l["buyer_type"].lower()
        row = {
            "ID": l["id"], "Segment": f"{cl['name']} ({cl['id']})", "Company": l["company"], "Website": l.get("website"),
            "Country": info["name"], "Region": info.get("region"), "City": l.get("city"), "State / region": l.get("state"),
            "Industry": l.get("industry") or cl["name"], "Employees": l.get("employees_estimate"),
            "Buyer type": "Distributor / importer" if dist else ("Contract manufacturer" if "contract" in l["buyer_type"].lower() or "cdmo" in l["buyer_type"].lower() else "Manufacturer"),
            "Fit (1-5)": fit_from(score), "Primary email": primary or None,
            "Email type": ("Role / generic" if generic else "Named person") if primary else None,
            "Mail server check": mx or None,
            "Other emails found": ", ".join(e for e in [*(str(l.get("other_emails") or "").replace(";", ",").split(",")),
                                                        email if email and not primary else ""] if e.strip()) or None,
            "Email found on": l.get("email_source_url") or (l.get("source_url") if primary else None),
            "Website check": "emails found" if primary else "no email published",
            "Phone": l.get("phone") or None, "LinkedIn": l.get("linkedin_url") or None,
            "OK to cold email": info.get("ok"), "Channel": info.get("channel"), "Email rule (country)": info.get("rule"),
            "Next action": nxt_action, "Recommended products": ", ".join(prods[:4]),
            "Product link 1": prod_rows[prods[0]].get("Email link (tracked)") if prods else None,
            "Product link 2": prod_rows[prods[1]].get("Email link (tracked)") if len(prods) > 1 else None,
            "Pitch notes": l.get("opening_line"), "Send status": "Not sent", "Sequence step": 0, "Replied?": "No",
            "Notes": " ".join(notes) or None, "Company description": l.get("description") or None,
            "Cluster_ID": cl["id"], "HS_Code": (", ".join(hs) + " (HS_UNVERIFIED)") if hs else "HS_UNVERIFIED (not proposed yet)",
            "Demand_Evidence": l.get("demand_evidence"), "Evidence level": l.get("evidence_level") or "",
            "Lead_Score": score, "Priority": pri,
            "Score breakdown": " + ".join(f"{k} {v}" for k, v in bd.items()),
            "Contact name": l.get("contact_name") or None, "Designation": l.get("designation") or None,
            "Contact source URL": l.get("contact_source_url") or None,
            "Pattern email (UNVERIFIED)": (f"{l['pattern_email']} (MX: {l.get('pattern_mx')})" if l.get("pattern_email") else None),
            "Source_URL": l.get("source_url"),
            "Other sources": ", ".join(l["other_source_urls"]) if isinstance(l.get("other_source_urls"), list) else l.get("other_source_urls"),
            "Sanctions check": l["sanctions"], "Date_Added": date,
        }
        r = ws.max_row + 1
        for c, col in enumerate(ML_COLS + EXTRA, start=1):
            if col == "Next follow-up":
                ws.cell(r, c, f'=IF(AND(LEFT(AC{r},4)="Sent",AF{r}<>"",AH{r}<>"Yes",AD{r}<3),AF{r}+4,"")')
            else:
                ws.cell(r, c, row.get(col))
        ws.cell(r, len(ML_COLS) + EXTRA.index("Date_Added") + 1).number_format = "dd-mmm-yyyy"
        l["mx"], l["primary_email"], l["priority"] = mx, primary, pri

    head_fill, extra_fill = PatternFill("solid", fgColor="12432F"), PatternFill("solid", fgColor="8A5A00")
    for c in ws[1]:
        c.font = Font(bold=True, color="FFFFFF")
        c.fill = extra_fill if c.value in EXTRA else head_fill
        c.alignment = Alignment(wrap_text=True, vertical="top")
    wide = {"Company": 30, "Website": 28, "Primary email": 30, "Recommended products": 34, "Pitch notes": 60, "Notes": 50,
            "Demand_Evidence": 60, "Source_URL": 40, "Next action": 28, "Score breakdown": 34, "Other sources": 30,
            "Sanctions check": 28, "HS_Code": 22, "Contact source URL": 30, "Email rule (country)": 22}
    for i, col in enumerate(ML_COLS + EXTRA, start=1):
        ws.column_dimensions[ws.cell(1, i).column_letter].width = wide.get(col, 13)
    ws.freeze_panes = "D2"
    ws.auto_filter.ref = ws.dimensions

    rj = wb.create_sheet("Rejected")
    rj.append(["Company", "Country", "Reason", "Source_URL"])
    for r in rejected:
        rj.append(list(r))
    hs_ws = wb.create_sheet("HS codes")
    hs_ws.append(["Product", "CAS", "Proposed HS (6-digit)", "Status"])
    for p in cl_products:
        hs_ws.append([p, prod_rows[p].get("CAS number"), cl.get("hs", {}).get(p, ""), "HS_UNVERIFIED" if cl.get("hs", {}).get(p) else "not proposed"])
    sm = wb.create_sheet("Summary")
    markets = sorted({l["_info"]["name"] for l in kept} | {country_info(r[1])["name"] for r in rejected if r[1]})
    sm.append(["Run date", date.isoformat()])
    sm.append(["Cluster", f"{cl['id']} {cl['name']}"])
    sm.append(["Leads kept", len(kept)])
    sm.append(["Leads rejected", len(rejected)])
    for m in markets:
        sm.append([f"{m}: A / B / C", f"{stats[(m, 'A')]} / {stats[(m, 'B')]} / {stats[(m, 'C')]}"])
    sm.append(["Named contact (any)", stats["named"]])
    sm.append(["Named-person email", stats["named_email"]])
    sm.append(["Generic inbox only", stats["generic_only"]])
    sm.append(["No usable email", stats["no_email"]])
    sm.append(["Sanctions lists date", sanc_date])
    for c, w in zip("ABCD", (30, 30, 70, 50)):
        for sheet in (rj, hs_ws, sm):
            sheet.column_dimensions[c].width = w
    for sheet in (rj, hs_ws):
        for c in sheet[1]:
            c.font = Font(bold=True, color="FFFFFF")
            c.fill = head_fill

    out.parent.mkdir(parents=True, exist_ok=True)
    wb.save(out)

    # Write IDs and check results back, so a later contacts pass keeps the same IDs.
    for l in kept:
        for k in ("_bd", "_info"):
            l.pop(k, None)
    src.write_text(json.dumps(kept + [l for l in leads if l.get("rejected_reason")], ensure_ascii=False, indent=1), encoding="utf-8")

    RUNS.mkdir(parents=True, exist_ok=True)
    log = RUNS / "run-log.csv"
    fields = ["date", "cluster", "markets", "file", "leads", "A", "B", "C", "named_contact", "named_email", "generic_only", "no_email", "rejected"]
    if log.exists():
        with open(log, encoding="utf-8-sig", newline="") as f:     # the app adds columns (emails_found); keep them
            rows = list(csv.DictReader(f))
    else:
        rows = []
    fields += [k for r in rows for k in r if k and k not in fields]
    fields = list(dict.fromkeys(fields))
    rows = [r for r in rows if r.get("file") != out.name]
    rows.append({"date": date.isoformat(), "cluster": cl["id"], "markets": ";".join(markets),
                 "file": out.name, "leads": len(kept), "A": sum(stats[(m, "A")] for m in markets),
                 "B": sum(stats[(m, "B")] for m in markets), "C": sum(stats[(m, "C")] for m in markets),
                 "named_contact": stats["named"], "named_email": stats["named_email"], "generic_only": stats["generic_only"],
                 "no_email": stats["no_email"], "rejected": len(rejected)})
    tmp = log.with_name(log.name + ".tmp")                       # write aside, then swap: never a half-written log
    with open(tmp, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)
    os.replace(tmp, log)

    shown = out.relative_to(ROOT) if out.resolve().is_relative_to(ROOT) else out
    print(f"Wrote {len(kept)} leads to {shown}  ({len(rejected)} rejected)")
    for m in markets:
        print(f"  {m}: A {stats[(m, 'A')]}, B {stats[(m, 'B')]}, C {stats[(m, 'C')]}")
    print(f"  named contact: {stats['named']} | named-person email: {stats['named_email']} | generic inbox only: "
          f"{stats['generic_only']} | no usable email: {stats['no_email']}")
    for r in rejected:
        print(f"  REJECTED {r[0]} ({r[1]}): {r[2]}")
    if warn_products:
        print(f"  WARNING: products not in the Products tab were dropped: {sorted(warn_products)}")


if __name__ == "__main__":
    main()
