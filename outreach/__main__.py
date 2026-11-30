"""Command line for the outreach app.

  python -m outreach                     start the app (dashboard + daily lead search), open the browser
  python -m outreach serve --no-browser  start without opening a browser (used by the Windows sign-in task)
  python -m outreach search [--dry-run] [--cluster C02] [--markets "UK,UAE"] [--per-market 10] [--target 20]
  python -m outreach status              next search, product groups switched on, last result
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import threading
import urllib.request
import webbrowser
from logging.handlers import RotatingFileHandler

from . import APP_ID, __version__, paths

DEFAULT_PORT = int(os.environ.get("PORT", "8765"))
log = logging.getLogger("outreach")


def setup_logging(console: bool) -> None:
    paths.LOGS.mkdir(parents=True, exist_ok=True)
    fmt = logging.Formatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s", "%Y-%m-%d %H:%M:%S")
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    file_handler = RotatingFileHandler(paths.LOGS / "app.log", maxBytes=1_000_000, backupCount=5, encoding="utf-8")
    file_handler.setFormatter(fmt)
    root.addHandler(file_handler)
    if console and sys.stderr:
        stream = logging.StreamHandler()
        stream.setFormatter(logging.Formatter("%(asctime)s %(message)s", "%H:%M:%S"))
        root.addHandler(stream)


def already_running(port: int) -> bool:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=2) as r:
            return json.loads(r.read()).get("app") == APP_ID
    except (OSError, ValueError):
        return False


def cmd_serve(args) -> int:
    from .scheduler import SearchScheduler
    from .web.server import App, serve
    from .workbook import MasterWorkbook

    url = f"http://localhost:{args.port}"
    if already_running(args.port):
        log.info("The app is already running at %s", url)
        if not args.no_browser:
            webbrowser.open(url)
        return 0
    store = MasterWorkbook()
    if not store.exists():
        log.error("Workbook not found: %s (check data-location.txt)", store.path)
        return 1
    try:
        store.upgrade()
    except Exception:  # noqa: BLE001 - e.g. open in Excel; the app still works, upgrade happens next start
        log.exception("Workbook upgrade skipped")
    scheduler = SearchScheduler(store)
    httpd = serve(App(store, scheduler, args.port))
    scheduler.start()
    log.info("Sheetal Outreach %s running at %s | workbook: %s", __version__, url, store.path)
    if not args.no_browser:
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        log.info("Stopped.")
    finally:
        scheduler.stop()
        httpd.server_close()
    return 0


def cmd_search(args) -> int:
    from .crawler import pipeline
    from .workbook import MasterWorkbook

    if already_running(args.port) and not args.dry_run:
        log.error("The app is running: use 'Find leads now' in the dashboard (avoids two searches at once).")
        return 1
    markets = [m.strip() for m in args.markets.split(",")] if args.markets else None
    summary = pipeline.run(MasterWorkbook(), cluster=args.cluster, markets=markets, per_market=args.per_market,
                           target=args.target, candidates_file=args.candidates, dry_run=args.dry_run,
                           progress=lambda phase, done, total: log.info("  %s", phase))
    for lead in summary.get("email_leads", []):
        log.info("  %-7s email found via %-10s %-38.38s %s", lead["id"], lead["via"], lead["company"], lead["email"])
    for lead in summary["leads"]:
        log.info("  %-7s %3s  %-38.38s %-15.15s %s", lead["id"] or "-", lead["score"], lead["company"],
                 lead["country"], lead["email"])
    for reason, n in summary["rejected"].items():
        log.info("  rejected %d: %s", n, reason)
    return 0


def cmd_status(_args) -> int:
    from .crawler import pipeline

    state = pipeline.load_state()
    print(f"Workbook:      {paths.MASTER}")
    print(f"Last search:   {state.get('last_run', 'never')} ({state.get('last_cluster', '-')})")
    nxt = pipeline.preview()
    print("Next search:   " + (nxt.get("error") or f"{nxt['cluster']['id']} {nxt['cluster']['name']} in {', '.join(nxt['markets'])}"))
    from .crawler import emailfind, settings
    from .leads import Leads
    from .workbook import MasterWorkbook
    ef = emailfind.overview(Leads(MasterWorkbook()).all()[1], settings.load())
    print(f"Email finder:  {ef['missing']} companies without an email ({ef['waiting']} due for a try, "
          f"{ef['gave_up']} given up) | Hunter {ef['hunter']['used']}/{ef['hunter']['cap']} this month"
          + ("" if ef["hunter"]["enabled"] else " (off: no key)"))
    for c in pipeline.cluster_overview():
        print(f"  {c['id']} {c['name']}: " + ("ON" if c["enabled"] else f"off, waiting for: {c['waiting_for']}"))
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m outreach", description="Sheetal Aromatics outreach app")
    ap.add_argument("--port", type=int, default=DEFAULT_PORT)
    sub = ap.add_subparsers(dest="command")
    s = sub.add_parser("serve", help="start the app (default)")
    s.add_argument("--no-browser", action="store_true")
    q = sub.add_parser("search", help="run one lead search from the command line")
    q.add_argument("--cluster")
    q.add_argument("--markets", help='comma-separated, e.g. "UK,UAE"')
    q.add_argument("--per-market", type=int)
    q.add_argument("--target", type=int)
    q.add_argument("--candidates", help="reuse a saved run file instead of the web search")
    q.add_argument("--dry-run", action="store_true", help="don't write the workbook")
    sub.add_parser("status", help="show the search rotation and settings")
    args = ap.parse_args(argv)
    if args.command is None:
        args.command, args.no_browser = "serve", False
    setup_logging(console=True)
    return {"serve": cmd_serve, "search": cmd_search, "status": cmd_status}[args.command](args)


if __name__ == "__main__":
    sys.exit(main())
