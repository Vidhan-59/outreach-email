"""Vercel entry point: every /api/* request of the online dashboard (see vercel.json). The page itself is served
as static files from public/ (copied from outreach/web/static at build time).

Settings: connect the Neon database (Vercel > Storage, which sets DATABASE_URL) and add DASHBOARD_PASSWORD.
Optional: AGENT_URL + AGENT_TOKEN (procurement agent). The daily search runs on the office PC (DEPLOY.md).
"""
import os
import sys
import threading

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
os.environ.setdefault("OUTREACH_STORAGE", "postgres")

from outreach.web.server import App, make_handler  # noqa: E402

_app = None
_lock = threading.Lock()


def _get_app() -> App:
    """Built on first use, so a missing setting shows as a message on the page rather than a crash."""
    global _app
    with _lock:
        if _app is None:
            from outreach.cloud_search import CloudSearch
            from outreach.workbook import CloudWorkbook

            _app = App(CloudWorkbook(), CloudSearch(), port=0)
        return _app


handler = make_handler(_get_app, cloud=True)
