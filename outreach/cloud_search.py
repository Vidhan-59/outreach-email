"""The daily lead search when the data is online (Neon).

The search runs on the office PC (the app started by Windows at sign-in), every day at 09:30 or as soon as the
PC is on after that. The PC saves to the same online database the Vercel dashboard reads, and keeps its live status
there (phase, progress, a heartbeat), so the dashboard shows the search like the PC app does.

"Find leads now" on Vercel can't start a program on the PC directly: it leaves a request in the database, and the
PC app picks it up within half a minute (when it is switched on).
"""
from __future__ import annotations

import datetime as dt
import json
import logging
import threading
import time

from . import paths, storage
from .crawler import pipeline
from .crawler import settings as search_settings

log = logging.getLogger(__name__)

STATUS_FILE = paths.RUNS / "search-status.json"
HEARTBEAT_SECONDS = 60
STALE_MINUTES = 20            # no heartbeat for this long: the search was stopped (PC switched off...)
REQUEST_HOURS = 2             # a "Find leads now" request the PC hasn't picked up by then is dropped


# --------------------------------------------------------------------------- status record
def read_status() -> dict:
    try:
        data = json.loads(storage.read_text(STATUS_FILE) or "{}")
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def write_status(status: dict) -> None:
    storage.write_text(STATUS_FILE, json.dumps(status, default=str))


def _age_minutes(iso: str | None) -> float:
    try:
        return (dt.datetime.now() - dt.datetime.fromisoformat(str(iso))).total_seconds() / 60
    except (TypeError, ValueError):
        return float("inf")


def pending_request(status: dict) -> bool:
    return bool(status.get("requested_by_dashboard")) and _age_minutes(status.get("requested")) < REQUEST_HOURS * 60


def is_running(status: dict) -> bool:
    if pending_request(status):
        return True
    return bool(status.get("running")) and _age_minutes(status.get("heartbeat")) < STALE_MINUTES


def searched_today() -> bool:
    state = pipeline.load_state()
    return dt.date.today().isoformat() in (state.get("last_attempt"), state.get("last_run"))


def _daily_time(cfg: dict) -> dt.time:
    hh, mm = cfg.get("schedule", {}).get("daily_time", "09:30").split(":")
    return dt.time(int(hh), int(mm))


# --------------------------------------------------------------------------- the PC side: live status while searching
class LiveStatus:
    """Written by the PC while it searches: started, phase/progress (at most every 5 s) and a heartbeat every
    minute. Status is cosmetic: a database hiccup never stops the search."""

    def __init__(self, reason: str):
        now = dt.datetime.now().isoformat(timespec="seconds")
        self.status = {"running": True, "reason": reason, "started": now, "heartbeat": now, "phase": "Starting",
                       "done": None, "total": None}
        self._lock, self._stop, self._last = threading.Lock(), threading.Event(), 0.0
        self._save(force=True)
        threading.Thread(target=self._beat, name="search-heartbeat", daemon=True).start()

    def _save(self, force: bool = False) -> None:
        with self._lock:
            if not force and time.monotonic() - self._last < 5:
                return
            self.status["heartbeat"] = dt.datetime.now().isoformat(timespec="seconds")
            self._last = time.monotonic()
            try:
                write_status(dict(self.status))
            except Exception as e:  # noqa: BLE001
                log.warning("Couldn't update the online search status: %s", type(e).__name__)

    def _beat(self) -> None:
        while not self._stop.wait(HEARTBEAT_SECONDS):
            self._save(force=True)

    def progress(self, phase: str, done, total) -> None:
        self.status.update(phase=phase, done=done, total=total)
        self._save()

    def finish(self) -> None:
        self._stop.set()
        self.status.update(running=False, finished=dt.datetime.now().isoformat(timespec="seconds"))
        self._save(force=True)


# --------------------------------------------------------------------------- the dashboard side (Vercel)
class CloudSearch:
    """Same interface as scheduler.SearchScheduler (status, run_now) for the online dashboard."""

    def next_run(self) -> str | None:
        cfg = search_settings.load()
        if not cfg.get("schedule", {}).get("enabled", True):
            return None
        now = dt.datetime.now()
        at = dt.datetime.combine(now.date(), _daily_time(cfg))
        if searched_today() or now >= at:
            at += dt.timedelta(days=1)
        return at.isoformat(timespec="minutes")

    def status(self) -> dict:
        cfg = search_settings.load()
        state = pipeline.load_state()
        live = read_status()
        running = is_running(live)
        last_error, last = state.get("last_error"), state.get("last_result")
        if last_error and last and last_error["when"] < last.get("finished", ""):
            last_error = None
        if live.get("running") and not running and not pending_request(live) and not last_error:
            last_error = {"when": live.get("heartbeat"),
                          "message": "The last search stopped before finishing (was the office PC switched off?)."}
        progress = None
        if pending_request(live):
            progress = {"phase": "Waiting for the office PC to start the search (it must be switched on)",
                        "done": None, "total": None, "reason": "manual", "started": live.get("requested")}
        elif running:
            progress = {k: live.get(k) for k in ("phase", "done", "total", "reason", "started")}
        return {
            "running": running, "progress": progress, "last_result": last, "last_error": last_error,
            "next_run": self.next_run(), "schedule": cfg.get("schedule", {}), "daily_target": cfg["daily_target"],
            "next_search": pipeline.preview(cfg), "clusters": pipeline.cluster_overview(cfg), "runs_on": "pc",
        }

    def run_now(self, reason: str = "manual", **_options) -> bool:
        """Leaves a search request for the office PC. False if a search is already running or requested."""
        if is_running(read_status()):
            return False
        write_status({"running": False, "requested_by_dashboard": True, "reason": reason,
                      "requested": dt.datetime.now().isoformat(timespec="seconds")})
        return True
