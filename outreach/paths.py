"""Where everything lives. Code stays in the project folder; contact data lives in a separate data folder
(outside OneDrive), named in data-location.txt.

Online data (Neon): on Vercel, OUTREACH_STORAGE=postgres. On the office PC, adding "database_url" to secrets.json
switches the app to the online data (python -m outreach go-online does it); the local Excel file is then left as it
was, and the app works on a downloaded copy of the online workbook.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent           # the project (code) folder
PACKAGE = Path(__file__).resolve().parent
STATIC = PACKAGE / "web" / "static"
LEAD_RUN_TOOLS = ROOT / "tools" / "lead_run"            # clusters.json, countries.json and the /lead-run helpers


def _load_dotenv(path: Path) -> None:
    """KEY=VALUE lines from .env into the environment (settings already set win). Not used by tests."""
    if os.environ.get("OUTREACH_LOCAL_ONLY") or not path.exists():
        return
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key, value = key.strip().removeprefix("export ").strip(), value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
        if key and value:
            os.environ.setdefault(key, value)


_load_dotenv(ROOT / ".env")


def _online_env() -> bool:
    return os.environ.get("OUTREACH_STORAGE", "").strip().lower() == "postgres"


def data_dir() -> Path:
    """OUTREACH_DATA, else (on Vercel) a temp folder for working copies, else the path in data-location.txt,
    else ./data."""
    if os.environ.get("OUTREACH_DATA"):
        return Path(os.environ["OUTREACH_DATA"])
    location = ROOT / "data-location.txt"
    if location.exists():
        text = location.read_text(encoding="utf-8").strip()
        if text:
            return Path(text)
    if _online_env():
        import tempfile                       # Vercel: records live in Neon, files here are only copies
        return Path(tempfile.gettempdir()) / "sheetal-outreach" / "data"
    return ROOT / "data"


DATA = data_dir()
# Private settings live beside the data folder (outside OneDrive and git): API keys, the agent connection,
# the online database address.
SECRETS_FILE = DATA.parent / "secrets.json"


def _secret(key: str) -> str | None:
    try:
        return json.loads(SECRETS_FILE.read_text(encoding="utf-8")).get(key) or None
    except (OSError, ValueError, AttributeError):
        return None


if not _online_env() and not os.environ.get("OUTREACH_LOCAL_ONLY") and _secret("database_url"):
    os.environ["OUTREACH_STORAGE"] = "postgres"              # the office PC, switched to the online data
    os.environ.setdefault("DATABASE_URL", _secret("database_url"))

ONLINE = _online_env()
LOCAL_MASTER = DATA / "outreach-master.xlsx"             # the PC's own Excel file (before going online)
MASTER = Path(os.environ.get("OUTREACH_XLSX") or (DATA / "online-copy" / "outreach-master.xlsx" if ONLINE else LOCAL_MASTER))
if ONLINE:
    # The /lead-run helpers (tools/lead_run/common.py) pick their own data folder; online it must be this one: on
    # Vercel only the temp folder is writable (they cache the sanctions lists there), and they read the same
    # working copy of the workbook.
    os.environ["OUTREACH_DATA"] = str(DATA)
    os.environ["OUTREACH_XLSX"] = str(MASTER)
RUNS = DATA / "runs"
LOGS = DATA / "logs"
# Backups sit beside the data folder; a test workbook (OUTREACH_XLSX) keeps its own. Online, backups are in Neon.
BACKUPS = MASTER.parent / "backups" if os.environ.get("OUTREACH_XLSX") else DATA.parent / "backups"
_sync_file = DATA.parent / "agent-sync.json"
AGENT_SYNC_FILE = _sync_file if _sync_file.exists() or not (ROOT / "agent-sync.json").exists() else ROOT / "agent-sync.json"
