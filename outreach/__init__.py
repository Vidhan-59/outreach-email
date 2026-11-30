"""Sheetal Aromatics outreach app: one local program that finds export buyers every day and tracks the
emails you send them.

    python -m outreach            start the app (dashboard + daily lead search) and open the browser
    python -m outreach --help     all commands

The Excel workbook stays the single record of every lead; sending email stays manual (your own mailbox).
"""

APP_ID = "sheetal-outreach"
__version__ = "2.0.0"

# Online (Vercel, GitHub Actions) the servers run on UTC: use India time so "today", the 09:30 search and the
# Activity log match the dashboard users' clock.
import os as _os
import time as _time

if _os.environ.get("OUTREACH_STORAGE", "").strip().lower() == "postgres" and hasattr(_time, "tzset"):
    _os.environ["TZ"] = _os.environ.get("OUTREACH_TZ", "Asia/Kolkata")
    _time.tzset()
