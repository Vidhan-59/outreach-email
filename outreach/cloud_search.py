"""The daily lead search online.

GitHub Actions runs it (.github/workflows/daily-search.yml): every day at 09:30 India time, or when "Find leads now"
in the dashboard asks GitHub to start it. The run keeps its live status (phase, progress, a heartbeat) in the
database, so the dashboard on Vercel shows it like the local app does. Same rules as the local scheduler: never two
searches at once, and a search started by hand before 09:30 counts as that day's search.

The repository is public, so the run's log is public: it shows counts and phases only, never companies or emails.
"""
from __future__ import annotations

import datetime as dt
import json
import logging
import os
import threading
import time

import requests

from . import paths, storage
from .crawler import pipeline
from .crawler import settings as search_settings

log = logging.getLogger(__name__)

STATUS_FILE = paths.RUNS / "search-status.json"
HEARTBEAT_SECONDS = 60
STALE_MINUTES = 20            # no heartbeat for this long: the run was stopped (e.g. GitHub's time limit)
QUEUED_MINUTES = 20           # asked GitHub to start but it never did
WORKFLOW = "daily-search.yml"


class DispatchError(Exception):
    pass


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


def is_running(status: dict) -> bool:
    if not status.get("running"):
        return False
    if status.get("queued"):
        return _age_minutes(status.get("requested")) < QUEUED_MINUTES
    return _age_minutes(status.get("heartbeat")) < STALE_MINUTES


def searched_today() -> bool:
    state = pipeline.load_state()
    return dt.date.today().isoformat() in (state.get("last_attempt"), state.get("last_run"))


def _daily_time(cfg: dict) -> dt.time:
    hh, mm = cfg.get("schedule", {}).get("daily_time", "09:30").split(":")
    return dt.time(int(hh), int(mm))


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
        if live.get("running") and not running and not last_error:
            last_error = {"when": live.get("heartbeat") or live.get("requested"),
                          "message": "The last search on GitHub stopped before finishing (see the GitHub Actions log)."}
        progress = None
        if running:
            progress = {k: live.get(k) for k in ("phase", "done", "total", "reason", "started")}
        return {
            "running": running, "progress": progress, "last_result": last, "last_error": last_error,
            "next_run": self.next_run(), "schedule": cfg.get("schedule", {}), "daily_target": cfg["daily_target"],
            "next_search": pipeline.preview(cfg), "clusters": pipeline.cluster_overview(cfg),
            "runs_on": "github", "run_url": live.get("run_url") if running else None,
        }

    def run_now(self, reason: str = "manual", **_options) -> bool:
        """Asks GitHub Actions to start a search. False if one is already running."""
        if is_running(read_status()):
            return False
        dispatch(reason)
        write_status({"running": True, "queued": True, "phase": "Waiting for GitHub to start the search",
                      "reason": reason, "requested": dt.datetime.now().isoformat(timespec="seconds")})
        return True


def dispatch(reason: str) -> None:
    token = os.environ.get("GITHUB_DISPATCH_TOKEN", "").strip()
    repo = os.environ.get("GITHUB_REPO", "").strip() or (
        f"{os.environ['VERCEL_GIT_REPO_OWNER']}/{os.environ['VERCEL_GIT_REPO_SLUG']}"
        if os.environ.get("VERCEL_GIT_REPO_OWNER") and os.environ.get("VERCEL_GIT_REPO_SLUG") else "")
    if not token or not repo:
        raise DispatchError("'Find leads now' needs GITHUB_DISPATCH_TOKEN and GITHUB_REPO in Vercel. The daily "
                            "09:30 search runs anyway; you can also start one from the repository's Actions tab.")
    r = requests.post(f"https://api.github.com/repos/{repo}/actions/workflows/{WORKFLOW}/dispatches",
                      headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
                               "X-GitHub-Api-Version": "2022-11-28"},
                      json={"ref": os.environ.get("GITHUB_BRANCH", "main"), "inputs": {"reason": reason}}, timeout=20)
    if r.status_code != 204:
        raise DispatchError(f"GitHub refused to start the search (HTTP {r.status_code}). Check GITHUB_DISPATCH_TOKEN.")


# --------------------------------------------------------------------------- the GitHub Actions side
def run_in_actions(reason: str, scheduled: bool, dry_run: bool = False, target: int | None = None) -> int:
    """One search inside GitHub Actions. Returns the process exit code."""
    from .workbook import CloudWorkbook

    if scheduled and searched_today():
        log.info("Today's search already ran; nothing to do.")
        return 0
    if scheduled and not search_settings.load().get("schedule", {}).get("enabled", True):
        log.info("The daily search is switched off in settings.json.")
        return 0
    store = CloudWorkbook()
    now = lambda: dt.datetime.now().isoformat(timespec="seconds")  # noqa: E731
    status = {"running": True, "queued": False, "reason": reason, "started": now(), "heartbeat": now(),
              "phase": "Starting", "done": None, "total": None, "run_url": _run_url()}
    lock, stop, last_write = threading.Lock(), threading.Event(), [0.0]

    def save(force: bool = False) -> None:
        with lock:
            if not force and time.monotonic() - last_write[0] < 5:
                return
            status["heartbeat"] = now()
            last_write[0] = time.monotonic()
            try:
                write_status(dict(status))
            except Exception as e:  # noqa: BLE001 - status is cosmetic; the search goes on
                log.warning("Couldn't update the live status: %s", type(e).__name__)

    def heartbeat() -> None:
        while not stop.wait(HEARTBEAT_SECONDS):
            save(force=True)

    def progress(phase: str, done, total) -> None:
        status.update(phase=phase, done=done, total=total)
        log.info("%s", phase)
        save()

    if not dry_run:
        state = pipeline.load_state()
        state["last_attempt"] = dt.date.today().isoformat()
        pipeline.save_state(state)
        save(force=True)
    beat = threading.Thread(target=heartbeat, daemon=True)
    beat.start()
    code, error = 0, None
    try:
        store.upgrade()
        summary = pipeline.run(store, dry_run=dry_run, target=target, progress=progress)
        log.info("Done: %d emails found for companies on file, %d candidates, %d new leads added%s.",
                 summary.get("emails_found", 0), summary.get("candidates", 0), summary.get("added", 0),
                 " (dry run: nothing saved)" if dry_run else "")
    except pipeline.SearchError as e:
        error, code = str(e), 1
        log.error("Search stopped: %s", e)
    except BaseException as e:  # noqa: BLE001 - incl. SystemExit from the shared /lead-run helpers
        error, code = (str(e) if isinstance(e, SystemExit) else type(e).__name__) or type(e).__name__, 1
        log.exception("Search failed")
    finally:
        stop.set()
        if error and not dry_run:
            try:
                state = pipeline.load_state()
                state["last_error"] = {"when": now(), "message": error}
                pipeline.save_state(state)
            except Exception:  # noqa: BLE001
                log.exception("Couldn't record the search error")
        status.update(running=False, finished=now())
        save(force=True)
    return code


def _run_url() -> str | None:
    if os.environ.get("GITHUB_RUN_ID") and os.environ.get("GITHUB_REPOSITORY"):
        server = os.environ.get("GITHUB_SERVER_URL", "https://github.com")
        return f"{server}/{os.environ['GITHUB_REPOSITORY']}/actions/runs/{os.environ['GITHUB_RUN_ID']}"
    return None
