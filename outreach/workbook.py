"""The master Excel workbook, the single record of every lead.

All writes go through MasterWorkbook.edit(): one lock for the whole app, a backup before every save, an atomic
swap into place, and a retry on a fresh copy if the file changed on disk meanwhile (e.g. saved in Excel).
"""
from __future__ import annotations

import datetime as dt
import logging
import os
import re
import shutil
import threading
import time
from copy import copy
from pathlib import Path
from typing import Callable, TypeVar

from openpyxl import load_workbook
from openpyxl.formatting.formatting import ConditionalFormattingList
from openpyxl.styles import Font, PatternFill
from openpyxl.utils import get_column_letter
from openpyxl.workbook.workbook import Workbook

from . import paths

log = logging.getLogger(__name__)
T = TypeVar("T")

SHEET = "Mailing List"
ACTIVITY = "Activity"
ADDED_ON, LEAD_SOURCE, EMAIL_ADDED = "Added on", "Lead source", "Email added"
NEW_COLUMNS = (ADDED_ON, LEAD_SOURCE, EMAIL_ADDED)     # added by the app to the original template
CRAWLER_SOURCE = "Daily crawler"
CONSENT_CHANNEL = "Email (consent request)"
RANGE_LIMIT = 5000              # dropdowns, colour rules and Dashboard formulas cover rows 2..RANGE_LIMIT
_OLD_LIMIT = 676
HEADER_FILL = PatternFill("solid", fgColor="12432F")
HEADER_FONT = Font(bold=True, color="FFFFFF")


class WorkbookLocked(Exception):
    """The file is open in Excel (Windows locks it), so it can't be replaced right now."""


def headers(ws) -> dict[str, int]:
    return {c.value: c.column for c in ws[1] if c.value}


def domain_of(url_or_email: str | None) -> str:
    s = (url_or_email or "").strip().lower()
    if "@" in s and "/" not in s:
        s = s.split("@", 1)[1]
    s = re.sub(r"^[a-z]+://", "", s).split("/")[0].split("?")[0]
    return re.sub(r"^www\d?\.", "", s)


def activity_sheet(wb: Workbook):
    if ACTIVITY in wb.sheetnames:
        return wb[ACTIVITY]
    ws = wb.create_sheet(ACTIVITY)
    ws.append(["Timestamp", "ID", "Company", "Action", "Details"])
    for c in ws[1]:
        c.font, c.fill = HEADER_FONT, HEADER_FILL
    for col, width in zip("ABCDE", (19, 9, 34, 26, 70)):
        ws.column_dimensions[col].width = width
    return ws


def follow_up_formula(letter: dict[str, str], r: int) -> str:
    """Excel's Next follow-up: Last sent + 4 days while the sequence runs (same rule as leads.next_follow_up)."""
    s, ls, rp, st = (f"{letter[k]}{r}" for k in ("Send status", "Last sent", "Replied?", "Sequence step"))
    consent = f',{letter["Channel"]}{r}<>"{CONSENT_CHANNEL}"' if "Channel" in letter else ""
    return f'=IF(AND(LEFT({s},4)="Sent",{ls}<>"",{rp}<>"Yes",{st}<3{consent}),{ls}+4,"")'


def log_activity(wb: Workbook, lead_id: str, company: str | None, action: str, details: str = "") -> None:
    activity_sheet(wb).append([dt.datetime.now().strftime("%Y-%m-%d %H:%M"), lead_id, company, action, details])


class MasterWorkbook:
    """All access to the workbook goes through one lock: on Windows a file that is open for reading can't be
    replaced, so a read running during a save would make the save fail."""

    def __init__(self, path: Path | None = None, backups: Path | None = None, keep: int = 60, keep_days: int = 30):
        self.path = Path(path or paths.MASTER)
        self.backups = Path(backups or paths.BACKUPS)
        self.keep, self.keep_days = keep, keep_days
        self._lock = threading.RLock()

    # ------------------------------------------------------------------ reading
    def exists(self) -> bool:
        return self.path.exists()

    def mtime(self) -> float:
        return self.path.stat().st_mtime

    def modified(self) -> dt.datetime:
        return dt.datetime.fromtimestamp(self.mtime())

    def read(self, reader: Callable[[Workbook], T]) -> T:
        """Runs reader(wb) on a read-only copy of the workbook, under the lock, and closes the file afterwards."""
        with self._lock:
            wb = load_workbook(self.path, read_only=True)
            try:
                return reader(wb)
            finally:
                wb.close()

    def download(self) -> bytes:
        with self._lock:
            return self.path.read_bytes()

    def read_activity(self, offset: int = 0, limit: int = 300) -> tuple[list[dict], int]:
        """A page of the Activity log, newest first, and the total number of entries."""
        def reader(wb):
            if ACTIVITY not in wb.sheetnames:
                return []
            return [r for r in wb[ACTIVITY].iter_rows(min_row=2, values_only=True) if any(v is not None for v in r)]
        rows = self.read(reader)
        keys = ["time", "id", "company", "action", "details"]
        rows.reverse()
        return [dict(zip(keys, r)) for r in rows[offset: offset + limit]], len(rows)

    # ------------------------------------------------------------------ writing
    def edit(self, change: Callable[[Workbook], T], retries: int = 3) -> T:
        """Loads the workbook, applies change(wb), saves it safely. Raises WorkbookLocked if Excel holds it."""
        with self._lock:
            for _ in range(retries):
                loaded = self.path.stat().st_mtime
                wb = load_workbook(self.path)
                result = change(wb)
                if self._save(wb, loaded):
                    return result
                log.info("Workbook changed on disk while saving; applying the change again on the new copy")
            raise RuntimeError("The workbook kept changing while saving. Try again in a moment.")

    def _save(self, wb: Workbook, loaded_mtime: float) -> bool:
        tmp = self.path.with_suffix(".saving.xlsx")
        wb.save(tmp)
        if self.path.stat().st_mtime != loaded_mtime:
            tmp.unlink(missing_ok=True)
            return False
        self._backup()
        for attempt in range(6):            # antivirus, OneDrive or a search indexer may hold the file briefly
            try:
                os.replace(tmp, self.path)
                return True
            except PermissionError as e:
                if attempt == 5:
                    tmp.unlink(missing_ok=True)
                    raise WorkbookLocked("The Excel file is open in Excel. Close it there, then try again.") from e
                time.sleep(0.25 * (attempt + 1))
        return True

    def _backup(self) -> None:
        """A backup before every save (newest `keep` kept) plus the first one of each day (kept `keep_days`)."""
        self.backups.mkdir(parents=True, exist_ok=True)
        now = dt.datetime.now()
        shutil.copy2(self.path, self.backups / f"outreach-master-{now:%Y%m%d-%H%M%S-%f}.xlsx")
        daily = self.backups / f"daily-outreach-master-{now:%Y%m%d}.xlsx"
        if not daily.exists():
            shutil.copy2(self.path, daily)
        for old in sorted(self.backups.glob("outreach-master-*.xlsx"))[: -self.keep]:
            old.unlink(missing_ok=True)
        for old in sorted(self.backups.glob("daily-outreach-master-*.xlsx"))[: -self.keep_days]:
            old.unlink(missing_ok=True)

    # ------------------------------------------------------------------ schema upkeep
    def needs_upgrade(self) -> bool:
        def reader(wb):
            ws = wb[SHEET]
            head = [c.value for c in next(ws.iter_rows(max_row=1))]
            second = [c.value for c in next(ws.iter_rows(min_row=2, max_row=2), [])]
            id_col = head.index("ID") if "ID" in head else None
            co_col = head.index("Company") if "Company" in head else None
            no_id = id_col is not None and co_col is not None and any(
                len(r) > max(id_col, co_col) and r[co_col] and not r[id_col]
                for r in ws.iter_rows(min_row=2, values_only=True))
            return head, second, no_id
        head, second, no_id = self.read(reader)
        if no_id or any(name not in head for name in NEW_COLUMNS):
            return True
        if "Next follow-up" in head and len(second) > head.index("Next follow-up"):
            formula = str(second[head.index("Next follow-up")] or "")
            return formula.startswith("=") and CONSENT_CHANNEL not in formula
        return False

    def upgrade(self) -> None:
        """Adds the app's columns (filled in for earlier crawler leads), extends ranges, refreshes formulas."""
        if self.needs_upgrade():
            self.edit(ensure_schema)
            log.info("Workbook upgraded (columns %s, follow-up formulas)", ", ".join(NEW_COLUMNS))


class CloudWorkbook(MasterWorkbook):
    """The same workbook kept online (storage.py blob store) instead of on disk.

    Reads use a local copy (paths.MASTER, so the /lead-run helpers that open the file directly see it too), refreshed
    whenever the online version changes. A save is accepted only if nobody saved since this copy was loaded;
    otherwise the change is applied again on the newer copy. The version replaced is kept as a backup."""

    META_TTL = 2.0      # seconds a version check is reused (one page load asks several times)

    def __init__(self, blobs=None, cache: Path | None = None):
        super().__init__(path=cache or paths.MASTER, backups=paths.BACKUPS)
        from . import storage
        self.blobs = blobs or storage.blobs()
        self.name = storage.WORKBOOK_BLOB
        self._version: int | None = None
        self._updated: dt.datetime | None = None
        self._checked = (0.0, None)

    # ------------------------------------------------------------------ the local copy
    def _meta(self):
        at, meta = self._checked
        if meta is None or time.monotonic() - at > self.META_TTL:
            meta = self.blobs.meta(self.name)
            self._checked = (time.monotonic(), meta)
        return meta

    def _sync(self) -> None:
        meta = self._meta()
        if meta is None:
            raise FileNotFoundError("The workbook is not online yet: run 'python -m outreach go-online' on the office PC.")
        if meta.version != self._version or not self.path.exists():
            blob = self.blobs.get(self.name)
            self._store_copy(blob.data, blob.version, blob.updated)

    def _store_copy(self, data: bytes, version: int, updated) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(self.path.name + ".tmp")
        tmp.write_bytes(data)
        os.replace(tmp, self.path)
        self._version, self._updated = version, updated

    # ------------------------------------------------------------------ reading
    def exists(self) -> bool:
        return self._meta() is not None

    def mtime(self) -> float:
        meta = self._meta()
        return float(meta.version) if meta else 0.0

    def modified(self) -> dt.datetime:
        """When the online workbook was last saved, in local time. Accepts whatever form the database driver
        returns (a datetime, epoch seconds or ISO text); falls back to now rather than failing the page."""
        meta = self._meta()
        when = meta.updated if meta else None
        try:
            if isinstance(when, (int, float)) and not isinstance(when, bool):
                when = dt.datetime.fromtimestamp(when, dt.timezone.utc)
            elif isinstance(when, str):
                when = dt.datetime.fromisoformat(when)
        except (ValueError, OverflowError, OSError):
            when = None
        if not isinstance(when, dt.datetime):
            return dt.datetime.now()
        return when.astimezone().replace(tzinfo=None) if when.tzinfo else when

    def read(self, reader: Callable[[Workbook], T]) -> T:
        with self._lock:
            self._sync()
            return super().read(reader)

    def download(self) -> bytes:
        with self._lock:
            self._sync()
            return self.path.read_bytes()

    # ------------------------------------------------------------------ writing
    def edit(self, change: Callable[[Workbook], T], retries: int = 4) -> T:
        import io

        with self._lock:
            for _ in range(retries):
                self._checked = (0.0, None)                 # always save against the latest version
                self._sync()
                before = self.path.read_bytes()
                wb = load_workbook(self.path)
                result = change(wb)
                buf = io.BytesIO()
                wb.save(buf)
                version = self.blobs.put(self.name, buf.getvalue(), expect=self._version)
                if version is not None:
                    self.blobs.backup(self.name, before)
                    self._store_copy(buf.getvalue(), version, dt.datetime.now(dt.timezone.utc))
                    self._checked = (0.0, None)
                    return result
                log.info("The online workbook changed while saving; applying the change again on the new copy")
            raise RuntimeError("The workbook kept changing while saving. Try again in a moment.")

    def replace(self, data: bytes) -> None:
        """Replaces the online workbook with an uploaded file (checked first); the current one becomes a backup."""
        import io

        wb = load_workbook(io.BytesIO(data))
        try:
            if SHEET not in wb.sheetnames or not {"ID", "Company", "Primary email"} <= set(headers(wb[SHEET])):
                raise ValueError(f"This file has no '{SHEET}' sheet with ID, Company and Primary email columns.")
        finally:
            wb.close()
        with self._lock:
            current = self.blobs.get(self.name)
            if current is not None:
                self.blobs.backup(self.name, current.data)
            version = self.blobs.put(self.name, data)
            self._store_copy(data, version, dt.datetime.now(dt.timezone.utc))
            self._checked = (0.0, None)
        self.upgrade()                                        # new columns / IDs for rows typed in Excel


def open_store() -> MasterWorkbook:
    """The workbook for this process: online when OUTREACH_STORAGE=postgres, else the local file."""
    from . import storage
    return CloudWorkbook() if storage.cloud() else MasterWorkbook()


def ensure_schema(wb: Workbook) -> None:
    ws = wb[SHEET]
    col = headers(ws)
    for name in NEW_COLUMNS:
        if name not in col:
            c = ws.cell(1, ws.max_column + 1, name)
            c._style = copy(ws.cell(1, 1)._style)
            ws.column_dimensions[c.column_letter].width = 15 if name == LEAD_SOURCE else 13
            col[name] = c.column
    note = re.compile(r"Added by daily crawler (\d{4}-\d{2}-\d{2})")
    for r in range(2, ws.max_row + 1):
        if ws.cell(r, col[ADDED_ON]).value:
            continue
        m = note.match(str(ws.cell(r, col["Notes"]).value or "")) if "Notes" in col else None
        if m:
            ws.cell(r, col[ADDED_ON]).value = dt.date.fromisoformat(m.group(1))
            ws.cell(r, col[ADDED_ON]).number_format = "dd-mmm-yyyy"
            ws.cell(r, col[LEAD_SOURCE]).value = CRAWLER_SOURCE
    if "Next follow-up" in col:                  # consent-request leads never get a follow-up (POPIA)
        letter = {name: get_column_letter(c) for name, c in col.items()}
        for r in range(2, ws.max_row + 1):
            cell = ws.cell(r, col["Next follow-up"])
            if isinstance(cell.value, str) and cell.value.startswith("=IF(") and CONSENT_CHANNEL not in cell.value:
                cell.value = follow_up_formula(letter, r)
    assign_missing_ids(wb, col)
    ws.auto_filter.ref = f"A1:{get_column_letter(ws.max_column)}{max(ws.max_row, 2)}"
    extend_ranges(wb)


ID_PATTERN = re.compile(r"SA-(\d+)")
KEY_COLUMNS = ("ID", "Company", "Website", "Primary email")


def _used_ids(ws, col) -> list[int]:
    return [int(m.group(1)) for r in range(2, ws.max_row + 1)
            if (m := ID_PATTERN.fullmatch(str(ws.cell(r, col["ID"]).value or "").strip()))]


def last_used_row(ws, col) -> int:
    """The last row with anything in ID, Company, Website or Primary email (1 when there are no leads)."""
    keys = [col[k] for k in KEY_COLUMNS if k in col]
    for r in range(ws.max_row, 1, -1):
        if any(ws.cell(r, c).value not in (None, "") for c in keys):
            return r
    return 1


def assign_missing_ids(wb: Workbook, col: dict | None = None) -> int:
    """Rows typed in by hand without an ID get the next SA-### so the app can track them."""
    ws = wb[SHEET]
    col = col or headers(ws)
    if "ID" not in col or "Company" not in col:
        return 0
    nxt = max(_used_ids(ws, col), default=0)
    n = 0
    for r in range(2, ws.max_row + 1):
        if ws.cell(r, col["Company"]).value and not str(ws.cell(r, col["ID"]).value or "").strip():
            nxt += 1
            n += 1
            ws.cell(r, col["ID"]).value = f"SA-{nxt:03d}"
            log_activity(wb, f"SA-{nxt:03d}", ws.cell(r, col["Company"]).value, "ID assigned", "row had no ID")
    return n


def extend_ranges(wb: Workbook) -> None:
    """The template's dropdowns, colour rules and Dashboard formulas stop at row 676; extend them."""
    ws = wb[SHEET]
    fix = lambda s: re.sub(rf"(?<=[A-Z]){_OLD_LIMIT}\b", str(RANGE_LIMIT), s)  # noqa: E731
    for dv in ws.data_validations.dataValidation:
        if str(_OLD_LIMIT) in str(dv.sqref):
            dv.sqref = fix(str(dv.sqref))
    if any(str(_OLD_LIMIT) in str(cf.sqref) for cf in ws.conditional_formatting):
        rebuilt = ConditionalFormattingList()
        for cf in ws.conditional_formatting:
            for rule in cf.rules:
                rebuilt.add(fix(str(cf.sqref)), rule)
        ws.conditional_formatting = rebuilt
    if "Dashboard" in wb.sheetnames:
        for row in wb["Dashboard"].iter_rows():
            for c in row:
                if isinstance(c.value, str) and c.value.startswith("=") and f"${_OLD_LIMIT}" in c.value:
                    c.value = c.value.replace(f"${_OLD_LIMIT}", f"${RANGE_LIMIT}")


def append_leads(wb: Workbook, rows: list[dict], source: str = CRAWLER_SOURCE) -> list[tuple[str, dict]]:
    """Adds lead rows (dicts keyed by Mailing List column) as new SA-### leads. Skips any whose website is already
    on file. Returns [(new id, row)]."""
    ensure_schema(wb)
    ws = wb[SHEET]
    col = headers(ws)
    on_file = {domain_of(ws.cell(r, col["Website"]).value) for r in range(2, ws.max_row + 1)
               if ws.cell(r, col["Website"]).value}
    todo = []
    for row in rows:                                   # skip sites on file, and repeats within this batch
        d = domain_of(row.get("Website"))
        if d and d not in on_file:
            on_file.add(d)
            todo.append(row)
    next_id = max(_used_ids(ws, col), default=0)
    last = last_used_row(ws, col)                       # never overwrite a row someone typed in by hand
    letter = {name: get_column_letter(c) for name, c in col.items()}
    today = dt.date.today()
    added = []
    for n, row in enumerate(todo, start=1):
        lead_id = f"SA-{next_id + n:03d}"
        r = last = last + 1
        values = {**row, "ID": lead_id, ADDED_ON: today, LEAD_SOURCE: source}
        for name, c in col.items():
            cell = ws.cell(r, c)
            if r > 2:
                cell._style = copy(ws.cell(2, c)._style)
            if name == "Next follow-up":
                cell.value = follow_up_formula(letter, r)
            else:
                cell.value = values.get(name)
        ws.cell(r, col[ADDED_ON]).number_format = "dd-mmm-yyyy"
        log_activity(wb, lead_id, row.get("Company"), "Added by daily crawler",
                     f"{row.get('Primary email')} · {row.get('Country')} · {row.get('Recommended products')}")
        added.append((lead_id, row))
    ws.auto_filter.ref = f"A1:{get_column_letter(ws.max_column)}{max(last, 2)}"
    return added
