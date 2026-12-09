"""Lead tracking rules: statuses, the 3-step email sequence, follow-up dates and the guard rails that stop an
email going to someone who must not get one. Sending itself is manual (the user's own mailbox)."""
from __future__ import annotations

import datetime as dt
import threading

from openpyxl.workbook.workbook import Workbook

from .integrations import agent_sync
from .workbook import ADDED_ON, EMAIL_ADDED, SHEET, MasterWorkbook, headers, log_activity

STATUS_OPTIONS = ["Not sent", "Queued", "Sent - step 1", "Sent - follow-up 1", "Sent - follow-up 2",
                  "Replied - interested", "Replied - not now", "Replied - not interested", "Bounced",
                  "Unsubscribed", "Do not email"]
SENT_STEPS = ["Sent - step 1", "Sent - follow-up 1", "Sent - follow-up 2"]
SUPPRESSED = {"Bounced", "Unsubscribed", "Do not email", "Replied - not interested"}
OUTCOMES = ["", "Sample requested", "Specs/COA sent", "Quoted", "Trial order", "Regular buyer",
            "Lost - price", "Lost - other", "Not a fit"]
OWNERS = ["", "Shailesh", "Vidhan"]
FOLLOW_UP_DAYS = 4
CONSENT_CHANNEL = "Email (consent request)"
DATE_FIELDS = {"First sent", "Last sent", "Reply date", ADDED_ON, EMAIL_ADDED}
# Fields the UI may change. Research columns are read-only from the app (edit them in Excel).
EDITABLE = {"Primary email", "Send status", "Sequence step", "First sent", "Last sent", "Replied?", "Reply date",
            "Outcome", "Owner", "Notes", "OK to cold email"}
REPLIES = {"replied-interested": "Replied - interested", "replied-not-now": "Replied - not now",
           "replied-not-interested": "Replied - not interested"}


class LeadError(ValueError):
    """A request the rules refuse (shown to the user as is)."""


# --------------------------------------------------------------------------- value helpers
def as_date(v) -> dt.date | None:
    """A date from a cell: a real date, ISO text, or common typed text. None when unreadable."""
    if isinstance(v, dt.datetime):
        return v.date()
    if isinstance(v, dt.date):
        return v
    if isinstance(v, (int, float)) and not isinstance(v, bool) and 20000 < v < 80000:   # Excel serial date
        return dt.date(1899, 12, 30) + dt.timedelta(days=int(v))
    s = str(v or "").strip()
    if not s:
        return None
    try:
        return dt.date.fromisoformat(s[:10])
    except ValueError:
        pass
    for fmt in ("%d-%b-%Y", "%d-%b-%y", "%d/%m/%Y", "%m/%d/%Y", "%d.%m.%Y", "%d %b %Y", "%d %B %Y", "%b %d, %Y"):
        try:
            return dt.datetime.strptime(s, fmt).date()
        except ValueError:
            continue
    return None


def as_int(v) -> int:
    try:
        return int(float(v or 0))
    except (TypeError, ValueError):
        return 0


def consent_only(lead: dict) -> bool:
    """POPIA (South Africa): one consent-request email, nothing more until they reply yes."""
    return lead.get("Channel") == CONSENT_CHANNEL


def next_follow_up(lead: dict) -> str | None:
    """4 days after the last send while the sequence runs (same rule as the Excel formula); never for consent leads."""
    last = as_date(lead.get("Last sent"))
    if (str(lead.get("Send status") or "").startswith("Sent") and last and lead.get("Replied?") != "Yes"
            and as_int(lead.get("Sequence step")) < 3 and not consent_only(lead)):
        return (last + dt.timedelta(days=FOLLOW_UP_DAYS)).isoformat()
    return None


def _json_value(name: str, v):
    if name in DATE_FIELDS:
        d = as_date(v)
        return d.isoformat() if d else (v or None)
    if isinstance(v, (dt.datetime, dt.date)):
        return v.isoformat()[:10]
    return v


def _read_leads(wb) -> tuple[list[str], list[dict]]:
    """All lead rows from a (read-only) workbook."""
    ws = wb[SHEET]
    rows_iter = ws.iter_rows(values_only=True)
    head = next(rows_iter, ())
    col = {name: i for i, name in enumerate(head) if name}
    contacts = agent_sync.read_contacts(wb)
    rows = []
    for i, values in enumerate(rows_iter, start=2):
        lead = {name: _json_value(name, values[c] if c < len(values) else None) for name, c in col.items()}
        if not lead.get("ID") and not lead.get("Company"):
            continue
        lead["_row"] = i
        lead["_contacts"] = contacts.get(lead.get("ID"), [])
        lead["Next follow-up"] = next_follow_up(lead)
        rows.append(lead)
    return list(col), rows


# What an email may say about a product: only what the Products tab records.
PRODUCT_FIELDS = ("CAS number", "Typical grade", "Physical form", "Applications", "Email link (tracked)")


def _read_products(wb) -> dict[str, dict]:
    """Products tab rows keyed by product name, with only PRODUCT_FIELDS that have a value. {} without the tab."""
    if "Products" not in wb.sheetnames:
        return {}
    rows_iter = wb["Products"].iter_rows(values_only=True)
    col = {name: i for i, name in enumerate(next(rows_iter, ())) if name}
    if "Product name" not in col:
        return {}
    cell = lambda values, name: values[col[name]] if name in col and col[name] < len(values) else None  # noqa: E731
    out = {}
    for values in rows_iter:
        name = str(cell(values, "Product name") or "").strip()
        if name:
            out[name] = {f: str(v).strip() for f in PRODUCT_FIELDS if (v := cell(values, f)) not in (None, "")}
    return out


def _read_all(wb) -> tuple[list[str], list[dict], dict[str, dict]]:
    return (*_read_leads(wb), _read_products(wb))


# --------------------------------------------------------------------------- service
class Leads:
    def __init__(self, store: MasterWorkbook):
        self.store = store
        # (file mtime, columns, rows, products)
        self._cache: tuple[float, list[str], list[dict], dict[str, dict]] | None = None
        self._cache_lock = threading.Lock()

    def _cached(self) -> tuple[float, list[str], list[dict], dict[str, dict]]:
        """The workbook's leads and products, re-read only when the file changed on disk."""
        with self._cache_lock:
            mtime = self.store.mtime()
            if not self._cache or self._cache[0] != mtime:
                self._cache = (mtime, *self.store.read(_read_all))
            return self._cache

    def all(self) -> tuple[list[str], list[dict]]:
        """Every lead (a fresh copy of each dict)."""
        _, columns, rows, _ = self._cached()
        return list(columns), [dict(r) for r in rows]

    def products(self) -> dict[str, dict]:
        """The Products tab (a fresh copy), for composing emails."""
        return {name: dict(p) for name, p in self._cached()[3].items()}

    def get(self, lead_id: str) -> dict:
        for lead in self.all()[1]:
            if lead.get("ID") == lead_id:
                return lead
        raise KeyError(f"Lead {lead_id} not found")

    def update(self, lead_id: str, changes: dict, label: str = "Edited", details: str = "") -> dict:
        bad = [f for f in changes if f not in EDITABLE]
        if bad:
            raise LeadError(f"These fields can't be edited from the app: {', '.join(bad)}")
        return self._change(lead_id, lambda _lead: (changes, label, details))

    def _change(self, lead_id: str, decide) -> dict:
        """decide(current lead) -> (changes, label, details), run inside the workbook lock on the copy being saved,
        so two clicks can't both act on the same old state (e.g. one email counted as two)."""
        def change(wb: Workbook):
            ws = wb[SHEET]
            col = headers(ws)
            row = next((r for r in range(2, ws.max_row + 1) if ws.cell(r, col["ID"]).value == lead_id), None)
            if row is None:
                raise KeyError(f"Lead {lead_id} not found")
            current = {name: _json_value(name, ws.cell(row, c).value) for name, c in col.items()}
            changes, label, details = decide(current)
            for field, value in changes.items():
                if field not in col:
                    raise LeadError(f"The workbook has no '{field}' column")
                cell = ws.cell(row, col[field])
                if field in DATE_FIELDS:
                    cell.value = as_date(value)
                    cell.number_format = "dd-mmm-yyyy"
                elif field == "Sequence step":
                    cell.value = as_int(value)
                else:
                    cell.value = value if value != "" else None
            log_activity(wb, lead_id, ws.cell(row, col["Company"]).value, label,
                         details or ", ".join(f"{k}: {v}" for k, v in changes.items()))

        self.store.edit(change)
        return self.get(lead_id)

    def act(self, lead_id: str, action: str, payload: dict | None = None) -> dict:
        payload = payload or {}
        today = dt.date.today().isoformat()
        force = bool(payload.get("force"))
        if action == "sent":
            def decide(lead: dict):
                status = lead.get("Send status") or "Not sent"
                step = as_int(lead.get("Sequence step"))
                if not force:
                    if not lead.get("Primary email"):
                        raise LeadError("This lead has no email address yet.")
                    if lead.get("OK to cold email") == "No":
                        raise LeadError("This lead is marked 'No' for cold email (country rule). Use LinkedIn or phone.")
                    if status in SUPPRESSED:
                        raise LeadError(f"This lead is '{status}'. It should not be emailed again.")
                    if consent_only(lead) and step >= 1 and lead.get("Replied?") != "Yes":
                        raise LeadError("Consent-request lead (POPIA): only one email is allowed until they reply yes.")
                    if step >= 3:
                        raise LeadError("All 3 emails have been sent to this lead.")
                    if status in SENT_STEPS and lead.get("Last sent") == today:
                        raise LeadError("An email was already recorded for this lead today.")
                step = min(step + 1, 3)
                changes = {"Send status": SENT_STEPS[step - 1], "Sequence step": step, "Last sent": today}
                if not lead.get("First sent"):
                    changes["First sent"] = today
                if payload.get("owner") in OWNERS[1:]:
                    changes["Owner"] = payload["owner"]
                return changes, f"Email sent (step {step})", str(payload.get("subject") or "")
            return self._change(lead_id, decide)
        if action in REPLIES:
            return self.update(lead_id, {"Send status": REPLIES[action], "Replied?": "Yes", "Reply date": today}, REPLIES[action])
        if action in ("bounced", "unsubscribed", "queued"):
            label = action.capitalize()
            return self.update(lead_id, {"Send status": label}, label)
        if action == "reset":
            return self.update(lead_id, {"Send status": "Not sent", "Sequence step": 0, "First sent": None,
                                         "Last sent": None, "Replied?": "No", "Reply date": None}, "Reset tracking")
        raise LeadError(f"Unknown action '{action}'")

    def activity(self, page: int = 1, size: int = 50) -> dict:
        page, size = max(1, page), min(max(1, size), 500)
        rows, total = self.store.read_activity((page - 1) * size, size)
        return {"activity": rows, "total": total, "page": page, "size": size}

    def options(self) -> dict:
        return {"status": STATUS_OPTIONS, "outcome": OUTCOMES, "owner": OWNERS, "followUpDays": FOLLOW_UP_DAYS}
