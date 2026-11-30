"""Tests never touch real data: local mode only, even on a PC whose secrets.json points at the online database
(tests of the online version use an in-memory store)."""
import os

os.environ["OUTREACH_LOCAL_ONLY"] = "1"
os.environ.pop("OUTREACH_STORAGE", None)
os.environ.pop("DATABASE_URL", None)
