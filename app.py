"""Vercel entry point (Python preset): every request, page and API, goes to `app`.

Settings (Vercel > Project > Settings > Environment Variables, or paste your .env there):
  DATABASE_URL (or Storage > Connect Database), DASHBOARD_PASSWORD, optional HUNTER_API_KEY.
On the PC, run the app with `python -m outreach` instead (see README.md).
"""
import os

os.environ.setdefault("OUTREACH_STORAGE", "postgres")     # online: the data is in Neon

from outreach.web.wsgi import app  # noqa: E402,F401
