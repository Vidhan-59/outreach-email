"""Where everything lives. Code stays in the project folder; contact data lives in a separate data folder
(outside OneDrive), named in data-location.txt."""
from __future__ import annotations

import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent           # the project (code) folder
PACKAGE = Path(__file__).resolve().parent
STATIC = PACKAGE / "web" / "static"
LEAD_RUN_TOOLS = ROOT / "tools" / "lead_run"            # clusters.json, countries.json and the /lead-run helpers


def data_dir() -> Path:
    """OUTREACH_DATA, else (online) a temp folder for working copies, else the path in data-location.txt, else ./data."""
    if os.environ.get("OUTREACH_DATA"):
        return Path(os.environ["OUTREACH_DATA"])
    if os.environ.get("OUTREACH_STORAGE", "").strip().lower() == "postgres":
        import tempfile                       # Vercel and GitHub Actions: records live in Neon, files are copies
        return Path(tempfile.gettempdir()) / "sheetal-outreach" / "data"
    location = ROOT / "data-location.txt"
    if location.exists():
        text = location.read_text(encoding="utf-8").strip()
        if text:
            return Path(text)
    return ROOT / "data"


DATA = data_dir()
MASTER = Path(os.environ.get("OUTREACH_XLSX") or DATA / "outreach-master.xlsx")
RUNS = DATA / "runs"
LOGS = DATA / "logs"
# Backups sit beside the data folder; a test workbook (OUTREACH_XLSX) keeps its own.
BACKUPS = MASTER.parent / "backups" if os.environ.get("OUTREACH_XLSX") else DATA.parent / "backups"
# Private settings live beside the data folder too (outside OneDrive and git): API keys, the agent connection.
SECRETS_FILE = DATA.parent / "secrets.json"
_sync_file = DATA.parent / "agent-sync.json"
AGENT_SYNC_FILE = _sync_file if _sync_file.exists() or not (ROOT / "agent-sync.json").exists() else ROOT / "agent-sync.json"
