"""Runs the lead search inside the app: once a day at the set time (or as soon as the app is running after that
time, if the PC was off), or when the user clicks "Find leads now". Never two searches at once. Live progress is
kept here for the dashboard.

With the data online (Neon), the PC also picks up "Find leads now" requests left by the Vercel dashboard and keeps
the live status in the database (cloud_search.py)."""
from __future__ import annotations

import datetime as dt
import logging
import threading
import time

from . import cloud_search, storage
from .crawler import pipeline
from .crawler import settings as search_settings
from .workbook import MasterWorkbook

log = logging.getLogger(__name__)

STARTUP_GRACE_SECONDS = 90      # after the app starts, wait a little before a catch-up search
TICK_SECONDS = 30
# Online: how often the PC looks for a "Find leads now" request from the Vercel dashboard. Not more often: every
# check wakes the free Neon database, which then stays awake (and uses free compute hours) for 5 minutes.
REQUEST_CHECK_SECONDS = 600


class SearchScheduler:
    def __init__(self, store: MasterWorkbook):
        self.store = store
        self._lock = threading.Lock()
        self._running = False
        self._progress: dict = {}
        self._error: str | None = None
        self._started_at = time.monotonic()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._done_on: str | None = None              # today's date once today's search is known to have run
        self._last_request_check = 0.0
        self._live: cloud_search.LiveStatus | None = None

    # ------------------------------------------------------------------ lifecycle
    def start(self) -> None:
        self._thread = threading.Thread(target=self._loop, name="lead-search-scheduler", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _loop(self) -> None:
        while not self._stop.wait(TICK_SECONDS):
            try:
                if self._due():
                    self.run_now(reason="scheduled")
                elif self._requested_online():
                    self.run_now(reason="requested from the online dashboard")
            except Exception:  # noqa: BLE001 - the loop must survive anything
                log.exception("Scheduler tick failed")

    def _requested_online(self) -> bool:
        if not storage.cloud() or self._running:
            return False
        if time.monotonic() - self._last_request_check < REQUEST_CHECK_SECONDS:
            return False
        self._last_request_check = time.monotonic()
        return cloud_search.pending_request(cloud_search.read_status())

    # ------------------------------------------------------------------ timing
    @staticmethod
    def _daily_time(cfg: dict) -> dt.time:
        hh, mm = cfg.get("schedule", {}).get("daily_time", "09:30").split(":")
        return dt.time(int(hh), int(mm))

    def _searched_today(self) -> bool:
        """True once today's search was tried (by this app) or completed (by any tool, e.g. the command line).
        Remembered for the day, so the 30-second tick doesn't re-read the record (online: wake the database)."""
        today = dt.date.today().isoformat()
        if self._done_on == today:
            return True
        state = pipeline.load_state()
        if today in (state.get("last_attempt"), state.get("last_run")):
            self._done_on = today
            return True
        return False

    def _due(self) -> bool:
        cfg = search_settings.load()
        if not cfg.get("schedule", {}).get("enabled", True) or self._running:
            return False
        if time.monotonic() - self._started_at < STARTUP_GRACE_SECONDS:
            return False
        return dt.datetime.now().time() >= self._daily_time(cfg) and not self._searched_today()

    def next_run(self) -> str | None:
        """When the next automatic search starts: today at the set time, tomorrow if today's already ran,
        or in a moment if the set time passed while the PC was off."""
        cfg = search_settings.load()
        if not cfg.get("schedule", {}).get("enabled", True):
            return None
        now = dt.datetime.now()
        today_at = dt.datetime.combine(now.date(), self._daily_time(cfg))
        if self._searched_today():
            return (today_at + dt.timedelta(days=1)).isoformat(timespec="minutes")
        if now < today_at:
            return today_at.isoformat(timespec="minutes")
        wait = max(0.0, STARTUP_GRACE_SECONDS - (time.monotonic() - self._started_at)) + TICK_SECONDS
        return (now + dt.timedelta(seconds=wait)).isoformat(timespec="minutes")

    # ------------------------------------------------------------------ running
    def run_now(self, reason: str = "manual", **options) -> bool:
        """Starts a search in the background. False if one is already running."""
        with self._lock:
            if self._running:
                return False
            self._running = True
            self._error = None
            self._progress = {"phase": "Starting", "done": None, "total": None, "reason": reason,
                              "started": dt.datetime.now().isoformat(timespec="seconds")}
        try:
            state = pipeline.load_state()
            state["last_attempt"] = dt.date.today().isoformat()
            pipeline.save_state(state)
            threading.Thread(target=self._run, kwargs=options, name="lead-search", daemon=True).start()
        except BaseException:
            with self._lock:                         # never leave the app stuck on "running"
                self._running = False
                self._progress = {}
            raise
        return True

    def _run(self, **options) -> None:
        log.info("Lead search started (%s)", self._progress.get("reason"))
        self._live = cloud_search.LiveStatus(self._progress.get("reason") or "manual") if storage.cloud() else None
        try:
            pipeline.run(self.store, progress=self._on_progress, **options)
        except pipeline.SearchError as e:
            self._error = str(e)
            log.warning("Lead search stopped: %s", e)
        except BaseException as e:  # noqa: BLE001 - incl. SystemExit from the shared /lead-run helpers
            self._error = (str(e) if isinstance(e, SystemExit) else f"{type(e).__name__}: {e}") or type(e).__name__
            log.exception("Lead search failed")
        finally:
            try:
                if self._error:
                    state = pipeline.load_state()
                    state["last_error"] = {"when": dt.datetime.now().isoformat(timespec="seconds"), "message": self._error}
                    pipeline.save_state(state)
            except Exception:  # noqa: BLE001
                log.exception("Couldn't record the search error")
            finally:
                if self._live:
                    self._live.finish()
                with self._lock:
                    self._running = False
                    self._progress = {}

    def _on_progress(self, phase: str, done: int | None, total: int | None) -> None:
        self._progress.update(phase=phase, done=done, total=total)
        if self._live:
            self._live.progress(phase, done, total)

    # ------------------------------------------------------------------ status for the dashboard
    def status(self) -> dict:
        cfg = search_settings.load()
        state = pipeline.load_state()
        last_error = state.get("last_error")
        last = state.get("last_result")
        if last_error and last and last_error["when"] < last.get("finished", ""):
            last_error = None                       # an older failure, since fixed by a successful search
        return {
            "running": self._running,
            "progress": dict(self._progress) if self._running else None,
            "last_result": last,
            "last_error": last_error,
            "next_run": self.next_run(),
            "schedule": cfg.get("schedule", {}),
            "daily_target": cfg["daily_target"],
            "next_search": pipeline.preview(cfg),
            "clusters": pipeline.cluster_overview(cfg),
        }
