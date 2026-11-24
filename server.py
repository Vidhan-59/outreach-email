"""Sheetal Aromatics outreach dashboard: a local web UI over data/outreach-master.xlsx.

Run:  python server.py        then open http://localhost:8765
The workbook stays the single source of truth: every change made in the UI is
written straight into the "Mailing List" sheet (and logged in an "Activity"
sheet), and edits made in Excel show up in the UI on the next refresh.
Close the file in Excel before saving from the UI (Excel locks it while open).
"""
import datetime as dt
import json
import mimetypes
import os
import shutil
import sys
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

from openpyxl import load_workbook

sys.path.insert(0, str(Path(__file__).resolve().parent))
import agent_sync  # noqa: E402
from openpyxl.styles import Font, PatternFill

ROOT = Path(__file__).resolve().parent
XLSX = Path(os.environ.get("OUTREACH_XLSX") or ROOT / "data" / "outreach-master.xlsx")
# Backups sit next to the workbook in use, so a test workbook never writes into the real backups.
BACKUPS = ROOT / "backups" if not os.environ.get("OUTREACH_XLSX") else XLSX.parent / "backups"
STATIC = ROOT / "static"
PORT = int(os.environ.get("PORT", "8765"))
SHEET = "Mailing List"
KEEP_BACKUPS = 30

STATUS_OPTIONS = ["Not sent", "Queued", "Sent - step 1", "Sent - follow-up 1", "Sent - follow-up 2",
                  "Replied - interested", "Replied - not now", "Replied - not interested", "Bounced",
                  "Unsubscribed", "Do not email"]
SENT_STEPS = ["Sent - step 1", "Sent - follow-up 1", "Sent - follow-up 2"]
SUPPRESSED = {"Bounced", "Unsubscribed", "Do not email", "Replied - not interested"}
OUTCOMES = ["", "Sample requested", "Specs/COA sent", "Quoted", "Trial order", "Regular buyer",
            "Lost - price", "Lost - other", "Not a fit"]
OWNERS = ["", "Shailesh", "Vidhan"]
FOLLOW_UP_DAYS = 4
DATE_FIELDS = {"First sent", "Last sent", "Reply date"}
# Fields the UI may write. Everything else (research data) is read-only from the UI.
EDITABLE = {"Primary email", "Send status", "Sequence step", "First sent", "Last sent", "Replied?", "Reply date",
            "Outcome", "Owner", "Notes", "OK to cold email"}

lock = threading.Lock()


# ------------------------------------------------------------------ workbook io
def _load():
    return load_workbook(XLSX)


def _headers(ws):
    return {c.value: c.column for c in ws[1] if c.value}


def _to_json(v):
    if isinstance(v, (dt.datetime, dt.date)):
        return v.date().isoformat() if isinstance(v, dt.datetime) else v.isoformat()
    return v


def _parse_date(v):
    if not v:
        return None
    if isinstance(v, (dt.date, dt.datetime)):
        return v if isinstance(v, dt.datetime) else dt.datetime.combine(v, dt.time())
    return dt.datetime.fromisoformat(str(v)[:10])


def _next_follow_up(r):
    """Same rule as the Excel formula: 4 days after the last send while a sequence runs."""
    last = r.get("Last sent")
    step = int(r.get("Sequence step") or 0)
    if str(r.get("Send status") or "").startswith("Sent") and last and r.get("Replied?") != "Yes" and step < 3:
        return (dt.date.fromisoformat(last) + dt.timedelta(days=FOLLOW_UP_DAYS)).isoformat()
    return None


def read_rows():
    wb = _load()
    ws = wb[SHEET]
    h = _headers(ws)
    agent_contacts = agent_sync.read_contacts(wb)
    rows = []
    for i, row in enumerate(ws.iter_rows(min_row=2, values_only=True), start=2):
        rec = {name: _to_json(row[col - 1]) for name, col in h.items()}
        if not rec.get("ID") and not rec.get("Company"):
            continue
        rec["_row"] = i
        rec["_contacts"] = agent_contacts.get(rec.get("ID"), [])
        rec["Next follow-up"] = _next_follow_up(rec)
        rows.append(rec)
    return [k for k in h], rows


def _find_row(ws, h, lead_id):
    for i in range(2, ws.max_row + 1):
        if ws.cell(row=i, column=h["ID"]).value == lead_id:
            return i
    raise KeyError(f"Lead {lead_id} not found")


def _activity_sheet(wb):
    if "Activity" in wb.sheetnames:
        return wb["Activity"]
    ws = wb.create_sheet("Activity")
    ws.append(["Timestamp", "ID", "Company", "Action", "Details"])
    for c in ws[1]:
        c.font = Font(bold=True, color="FFFFFF")
        c.fill = PatternFill("solid", fgColor="12432F")
    for col, w in zip("ABCDE", (19, 9, 34, 26, 70)):
        ws.column_dimensions[col].width = w
    return ws


def _backup():
    BACKUPS.mkdir(exist_ok=True)
    stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    shutil.copy2(XLSX, BACKUPS / f"outreach-master-{stamp}.xlsx")
    olds = sorted(BACKUPS.glob("outreach-master-*.xlsx"))
    for old in olds[:-KEEP_BACKUPS]:
        old.unlink(missing_ok=True)


def _save(wb):
    tmp = XLSX.with_suffix(".saving.xlsx")
    wb.save(tmp)
    try:
        _backup()
        os.replace(tmp, XLSX)
    except PermissionError:
        tmp.unlink(missing_ok=True)
        raise


def apply_changes(lead_id, changes, action_label, details=""):
    """Writes the given field changes for one lead and logs the action."""
    with lock:
        wb = _load()
        ws = wb[SHEET]
        h = _headers(ws)
        r = _find_row(ws, h, lead_id)
        for field, value in changes.items():
            if field not in EDITABLE or field not in h:
                raise ValueError(f"Field '{field}' can't be edited from the dashboard")
            cell = ws.cell(row=r, column=h[field])
            if field in DATE_FIELDS:
                cell.value = _parse_date(value)
                cell.number_format = "dd-mmm-yyyy"
            elif field == "Sequence step":
                cell.value = int(value or 0)
            else:
                cell.value = value if value != "" else None
        company = ws.cell(row=r, column=h["Company"]).value
        act = _activity_sheet(wb)
        act.append([dt.datetime.now().strftime("%Y-%m-%d %H:%M"), lead_id, company, action_label,
                    details or ", ".join(f"{k}: {v}" for k, v in changes.items())])
        _save(wb)


def lead_by_id(lead_id):
    _, rows = read_rows()
    for rec in rows:
        if rec.get("ID") == lead_id:
            return rec
    raise KeyError(f"Lead {lead_id} not found")


def do_action(lead_id, action, payload):
    lead = lead_by_id(lead_id)
    today = dt.date.today().isoformat()
    status = lead.get("Send status") or "Not sent"
    if action == "sent":
        if lead.get("OK to cold email") == "No" and not payload.get("force"):
            raise ValueError("This lead is marked 'No' for cold email (country rule). Use LinkedIn or phone.")
        if status in SUPPRESSED and not payload.get("force"):
            raise ValueError(f"This lead is '{status}'. It should not be emailed again.")
        step = min(int(lead.get("Sequence step") or 0) + 1, 3)
        changes = {"Send status": SENT_STEPS[step - 1], "Sequence step": step, "Last sent": today}
        if not lead.get("First sent"):
            changes["First sent"] = today
        if payload.get("owner"):
            changes["Owner"] = payload["owner"]
        apply_changes(lead_id, changes, f"Email sent (step {step})", payload.get("subject", ""))
    elif action in ("replied-interested", "replied-not-now", "replied-not-interested"):
        label = {"replied-interested": "Replied - interested", "replied-not-now": "Replied - not now",
                 "replied-not-interested": "Replied - not interested"}[action]
        apply_changes(lead_id, {"Send status": label, "Replied?": "Yes", "Reply date": today}, label)
    elif action == "bounced":
        apply_changes(lead_id, {"Send status": "Bounced"}, "Bounced")
    elif action == "unsubscribed":
        apply_changes(lead_id, {"Send status": "Unsubscribed"}, "Unsubscribed")
    elif action == "queued":
        apply_changes(lead_id, {"Send status": "Queued"}, "Queued")
    elif action == "reset":
        apply_changes(lead_id, {"Send status": "Not sent", "Sequence step": 0, "First sent": None, "Last sent": None,
                                "Replied?": "No", "Reply date": None}, "Reset tracking")
    else:
        raise ValueError(f"Unknown action '{action}'")
    return lead_by_id(lead_id)


def read_activity(limit=300):
    wb = load_workbook(XLSX, read_only=True)
    if "Activity" not in wb.sheetnames:
        return []
    rows = list(wb["Activity"].iter_rows(min_row=2, values_only=True))
    wb.close()
    return [dict(zip(["time", "id", "company", "action", "details"], r)) for r in rows[-limit:]][::-1]


# ---------------------------------------------------------------------- http
class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):  # quieter console
        if "/api/" in (args[0] if args else ""):
            sys.stderr.write("%s\n" % (fmt % args))

    def _json(self, code, obj):
        body = json.dumps(obj, default=str).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(n) or b"{}")

    def do_GET(self):
        path = urlparse(self.path).path
        try:
            if path == "/api/data":
                columns, rows = read_rows()
                mtime = dt.datetime.fromtimestamp(XLSX.stat().st_mtime).strftime("%d %b %Y, %H:%M")
                return self._json(200, {"columns": columns, "rows": rows, "file": str(XLSX), "modified": mtime,
                                        "options": {"status": STATUS_OPTIONS, "outcome": OUTCOMES, "owner": OWNERS},
                                        "followUpDays": FOLLOW_UP_DAYS, "today": dt.date.today().isoformat(),
                                        "agent": agent_sync.config() is not None})
            if path == "/api/activity":
                return self._json(200, {"activity": read_activity()})
            return self._static(path)
        except Exception as e:  # noqa: BLE001
            return self._json(500, {"error": str(e)})

    def do_POST(self):
        path = urlparse(self.path).path
        # Local tool: only accept requests from this page, not from other sites.
        origin = self.headers.get("Origin")
        if origin and urlparse(origin).hostname not in ("localhost", "127.0.0.1"):
            return self._json(403, {"error": "Forbidden origin"})
        try:
            data = self._body()
            if path == "/api/update":
                apply_changes(data["id"], data["changes"], data.get("label") or "Edited")
                return self._json(200, {"lead": lead_by_id(data["id"])})
            if path == "/api/action":
                return self._json(200, {"lead": do_action(data["id"], data["action"], data)})
            if path == "/api/agent/push":
                _, rows = read_rows()
                return self._json(200, agent_sync.push(rows))
            if path == "/api/agent/pull":
                payload = agent_sync.fetch_contacts()
                with lock:
                    wb = _load()
                    summary = agent_sync.apply_pull(wb, payload, _headers, _activity_sheet)
                    _save(wb)
                return self._json(200, summary)
            return self._json(404, {"error": "Not found"})
        except PermissionError:
            return self._json(423, {"error": "The Excel file is open in Excel. Close it there, then try again."})
        except (KeyError, ValueError) as e:
            return self._json(400, {"error": str(e).strip("'\"")})
        except Exception as e:  # noqa: BLE001
            return self._json(500, {"error": str(e)})

    def _static(self, path):
        rel = "index.html" if path in ("/", "") else path.lstrip("/")
        f = (STATIC / rel).resolve()
        if STATIC not in f.parents or not f.is_file():
            self.send_response(404)
            self.end_headers()
            return
        body = f.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", (mimetypes.guess_type(f.name)[0] or "application/octet-stream") + "; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def main():
    if not XLSX.exists():
        sys.exit(f"Workbook not found: {XLSX}")
    server = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    url = f"http://localhost:{PORT}"
    print(f"Outreach dashboard running at {url}  (Ctrl+C to stop)\nWorkbook: {XLSX}")
    if "--no-browser" not in sys.argv:
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")


if __name__ == "__main__":
    main()
