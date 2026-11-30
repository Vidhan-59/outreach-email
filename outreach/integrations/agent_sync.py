"""Sync between this local dashboard and the deployed procurement contact agent (Vercel).

Push: sends the Mailing List companies to the agent (POST /api/sync/companies).
Pull: fetches the contacts the agent found (GET /api/sync/contacts), writes them to a
      "Contacts" sheet in the workbook, fills empty Primary emails with the best
      verified buyer contact, and marks emails suppressed in the agent as Unsubscribed.

Configure with environment variables AGENT_URL and AGENT_TOKEN, or a file
agent-sync.json in the project folder: {"url": "https://your-agent.vercel.app", "token": "..."}
(the token is the agent's SYNC_API_TOKEN; keep the file private).
"""
import datetime as dt
import hashlib
import json
import os
import urllib.error
import urllib.request

from openpyxl.styles import Font, PatternFill

from .. import paths
CONTACTS_SHEET = "Contacts"
CONTACT_COLUMNS = ["Company ID", "Company", "Name", "Title", "Role", "Email", "Verification", "OK to cold email",
                   "Country", "Why this person", "Email source", "Source page", "Compliance note", "Collected",
                   "Agent contact ID"]
TIER = {1: "Procurement", 2: "Technical / product", 3: "Owner / executive", 9: "Other"}
PUSH_FIELDS = {"ID": "id", "Company": "name", "Website": "website", "Country": "country", "Segment": "segment",
               "Industry": "industry", "Company description": "description", "Fit (1-5)": "fit", "Employees": "employees"}


def config():
    url = os.environ.get("AGENT_URL")
    token = os.environ.get("AGENT_TOKEN")
    cfg_file = paths.AGENT_SYNC_FILE
    if (not url or not token) and cfg_file.exists():
        data = json.loads(cfg_file.read_text(encoding="utf-8"))
        url, token = url or data.get("url"), token or data.get("token")
    if not url or not token:
        return None
    return {"url": url.rstrip("/"), "token": token}


def _request(method, path, body=None):
    cfg = config()
    if not cfg:
        raise ValueError("Agent sync is not configured: create agent-sync.json with the agent URL and SYNC_API_TOKEN.")
    req = urllib.request.Request(
        cfg["url"] + path,
        method=method,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"Authorization": f"Bearer {cfg['token']}", "Content-Type": "application/json", "User-Agent": "outreach-dashboard"},
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", "replace")[:300]
        raise ValueError(f"Agent returned {e.code}: {detail}") from None
    except urllib.error.URLError as e:
        raise ValueError(f"Could not reach the agent at {cfg['url']}: {e.reason}") from None


def push(rows):
    """rows: Mailing List records as read by server.read_rows()."""
    companies = []
    for r in rows:
        if not r.get("Company") or not r.get("Website"):
            continue
        item = {}
        for col, key in PUSH_FIELDS.items():
            v = r.get(col)
            if v in (None, ""):
                continue
            if key in ("fit", "employees"):
                try:
                    v = int(v)
                except (TypeError, ValueError):
                    continue
            item[key] = str(v)[:2000] if isinstance(v, str) else v
        companies.append(item)
    result = _request("POST", "/api/sync/companies", {"companies": companies})
    return {"sent": len(companies), **result}


def fetch_contacts():
    return _request("GET", "/api/sync/contacts")


def _sha(value):
    return hashlib.sha256(value.strip().lower().encode()).hexdigest()


def _next_action_after_contact(current, channel):
    """Next action once the agent has supplied an email. Only "we have no email" steps become ready:
    a human decision such as "Review fit before contacting" is kept, and consent-request leads keep
    their consent-only label."""
    current = str(current or "").strip()
    if current.startswith("Review fit"):
        return current
    if channel == "Email (consent request)":
        return "Ready to email: consent request only"
    if current.startswith("Ready to email"):
        return current
    return "Ready to email"


def apply_pull(wb, payload, headers_fn, activity_fn):
    """Writes agent contacts into the workbook. Returns a summary dict. Caller saves the workbook."""
    contacts = payload.get("contacts", [])
    suppressed = set(payload.get("suppressedEmailHashes", []))

    # 1) Replace the Contacts sheet.
    if CONTACTS_SHEET in wb.sheetnames:
        del wb[CONTACTS_SHEET]
    ws = wb.create_sheet(CONTACTS_SHEET)
    ws.append(CONTACT_COLUMNS)
    for c in ws[1]:
        c.font = Font(bold=True, color="FFFFFF")
        c.fill = PatternFill("solid", fgColor="12432F")
    for col, width in zip("ABCDEFGHIJKLMNO", (11, 30, 24, 30, 18, 34, 12, 10, 15, 44, 12, 30, 50, 12, 12)):
        ws.column_dimensions[col].width = width
    ws.freeze_panes = "C2"
    by_company = {}
    for c in contacts:
        by_company.setdefault(c["company_id"], []).append(c)
        collected = (c.get("collected_at") or "")[:10]
        ws.append([c["company_id"], c.get("company"), c.get("full_name"), c.get("title"), TIER.get(c.get("role_tier") or 9, "Other"),
                   c["email"], c.get("verification_status"), "Yes" if c.get("email_allowed") else "No", c.get("country"),
                   c.get("role_reason"), c.get("email_source"), c.get("source_url"), c.get("compliance_note"),
                   dt.date.fromisoformat(collected) if collected else None, c.get("id")])
        ws.cell(row=ws.max_row, column=14).number_format = "dd-mmm-yyyy"
    ws.auto_filter.ref = f"A1:O{max(ws.max_row, 1)}"

    # 2) Fill empty Primary emails and apply suppressions on the Mailing List.
    ml = wb["Mailing List"]
    h = headers_fn(ml)
    act = activity_fn(wb)
    filled = unsubscribed = 0
    now = dt.datetime.now().strftime("%Y-%m-%d %H:%M")
    for row in range(2, ml.max_row + 1):
        lead_id = ml.cell(row=row, column=h["ID"]).value
        if not lead_id:
            continue
        cell = lambda name: ml.cell(row=row, column=h[name])  # noqa: E731
        primary = (cell("Primary email").value or "").strip()
        if primary and _sha(primary) in suppressed and cell("Send status").value not in ("Unsubscribed", "Do not email", "Bounced"):
            cell("Send status").value = "Unsubscribed"
            act.append([now, lead_id, cell("Company").value, "Unsubscribed (from agent)", primary])
            unsubscribed += 1
            continue
        found = by_company.get(lead_id)
        if not found:
            continue
        # Only contacts we may email and whose address checked out can become the Primary email.
        usable = [c for c in found if c.get("email_allowed") and c.get("verification_status") in ("valid", "accept_all")]
        if not usable:      # still listed in the Contacts sheet and the lead drawer, never offered as an address
            continue
        best = sorted(usable, key=lambda c: (c.get("role_tier") or 9, c.get("verification_status") != "valid"))[0]
        # Upgrade a generic inbox (info@, sales@) to a named buyer, but never mid-sequence.
        generic = str(cell("Email type").value or "").startswith("Role / generic")
        not_started = (cell("Send status").value or "Not sent") == "Not sent"
        upgrade = bool(primary) and generic and not_started and (best.get("role_tier") or 9) in (1, 2) \
            and best.get("verification_status") in ("valid", "accept_all") and best["email"] != primary
        others = [c["email"] for c in usable if c["email"] != (best["email"] if upgrade or not primary else primary)]
        if upgrade:
            others.insert(0, primary)
        existing_other = cell("Other emails found").value or ""
        merged = ", ".join(dict.fromkeys([*filter(None, (e.strip() for e in existing_other.split(","))), *others]))
        merged = ", ".join(e for e in merged.split(", ") if e and e != (best["email"] if upgrade or not primary else primary))
        cell("Other emails found").value = merged[:1000] or None
        if primary and not upgrade:
            continue
        cell("Primary email").value = best["email"]
        cell("Email type").value = f"Named person (agent: {TIER.get(best.get('role_tier') or 9, 'Other')})"
        cell("Mail server check").value = best.get("verification_status")
        cell("Email found on").value = best.get("source_url") or f"Agent ({best.get('email_source')})"
        if "Next action" in h and cell("OK to cold email").value != "No":
            cell("Next action").value = _next_action_after_contact(cell("Next action").value, cell("Channel").value
                                                                   if "Channel" in h else None)
        act.append([now, lead_id, cell("Company").value,
                    "Primary email upgraded by agent" if upgrade else "Contact added by agent",
                    f"{best.get('full_name') or ''} {best.get('title') or ''} <{best['email']}>".strip()])
        filled += 1
    return {"contacts": len(contacts), "companiesWithContacts": len(by_company), "primaryFilled": filled,
            "unsubscribed": unsubscribed}


def read_contacts(wb_readonly):
    """Contacts sheet → {company_id: [contact dicts]} for the UI."""
    if CONTACTS_SHEET not in wb_readonly.sheetnames:
        return {}
    out = {}
    rows = wb_readonly[CONTACTS_SHEET].iter_rows(min_row=2, values_only=True)
    for r in rows:
        if not r or not r[0]:
            continue
        rec = dict(zip(CONTACT_COLUMNS, r))
        if isinstance(rec.get("Collected"), (dt.date, dt.datetime)):
            rec["Collected"] = rec["Collected"].isoformat()[:10]
        out.setdefault(rec["Company ID"], []).append(rec)
    return out
