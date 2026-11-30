"""Vercel entry point: every /api/* request of the online dashboard (see vercel.json). The page itself is served
as static files from public/ (copied from outreach/web/static at build time).

Settings (Vercel > Project > Settings > Environment Variables):
  OUTREACH_STORAGE=postgres, DATABASE_URL, SESSION_SECRET, DASHBOARD_PASSWORD_HASH
  optional: GITHUB_DISPATCH_TOKEN + GITHUB_REPO ("Find leads now"), AGENT_URL + AGENT_TOKEN (procurement agent)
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
