"""Shared helpers for the /lead-run tools. Standard library + openpyxl only; every data source is free."""
import json
import os
import re
import unicodedata
from pathlib import Path

from openpyxl import load_workbook

ROOT = Path(__file__).resolve().parents[2]          # outreach-dashboard/
TOOLS = Path(__file__).resolve().parent
# The same honest identity as the app's crawler (outreach/crawler/crawl.py): who is fetching and how to reach us.
BOT_UA = "Mozilla/5.0 (compatible; SheetalAromaticsLeadBot/1.0; +https://www.sheetalaromatics.com; info@sheetalaromatics.com)"


def _data_dir():
    """The data folder: OUTREACH_DATA, else the path in data-location.txt (kept outside OneDrive), else ./data."""
    if os.environ.get("OUTREACH_DATA"):
        return Path(os.environ["OUTREACH_DATA"])
    loc = ROOT / "data-location.txt"
    if loc.exists() and loc.read_text(encoding="utf-8").strip():
        return Path(loc.read_text(encoding="utf-8").strip())
    return ROOT / "data"


# Contact data lives only here (never in git). LEAD_RUN_DATA points the tools at a copy (for testing).
DATA = Path(os.environ.get("LEAD_RUN_DATA") or _data_dir())
MASTER = Path(os.environ.get("OUTREACH_XLSX") or DATA / "outreach-master.xlsx")   # same override as the app
RUNS = DATA / "runs"
CACHE = DATA / "cache"


def load_json(name):
    return json.loads((TOOLS / name).read_text(encoding="utf-8"))


def clusters():
    return load_json("clusters.json")["clusters"]


def find_cluster(key):
    key = key.strip().lower()
    for c in clusters():
        if key in (c["slug"].lower(), c["id"].lower()):
            return c
    raise SystemExit(f"Unknown cluster '{key}'. Known: " + ", ".join(f"{c['slug']} ({c['id']})" for c in clusters()))


EU_RULE = "GDPR legitimate interest: relevant B2B offer, say where you found the address, one-click opt-out, keep a record."
EU_FLAG = "EU lead: GDPR legitimate interest. State the data source, one-click opt-out."


_countries_cache = {}


def countries():
    """{alias: info} from countries.json, re-read only when the file changes."""
    stamp = (TOOLS / "countries.json").stat().st_mtime
    if _countries_cache.get("stamp") != stamp:
        _countries_cache.update(stamp=stamp, value=_load_countries())
    return _countries_cache["value"]


def _load_countries():
    data = load_json("countries.json")
    table = {}
    for name, info in data["countries"].items():
        if info.get("eu"):
            info = {"rule": EU_RULE, "flag": EU_FLAG, **info}
        info = {**data["default"], **info, "name": name}
        for alias in [name, *info.get("aliases", [])]:
            table[alias.lower()] = info
    return table, data["default"]


def country_info(name):
    table, default = countries()
    info = table.get(str(name or "").strip().lower())
    return dict(info) if info else {**default, "name": str(name or "").strip(), "unknown": True}


def products():
    """Products tab rows keyed by product name."""
    wb = load_workbook(MASTER, read_only=True, data_only=True)
    rows = list(wb["Products"].iter_rows(values_only=True))
    head = rows[0]
    out = {}
    for r in rows[1:]:
        if r and r[head.index("Product name")]:
            rec = dict(zip(head, r))
            out[rec["Product name"]] = rec
    wb.close()
    return out


def cluster_products(cluster):
    """Expands a cluster's 'products' and 'categories' into Products-tab names."""
    prods = products()
    names = list(cluster.get("products", []))
    for cat in cluster.get("categories", []):
        names += [n for n, r in prods.items() if r.get("Category") == cat and n not in names]
    missing = [n for n in names if n not in prods]
    if missing:
        raise SystemExit(f"clusters.json names products that are not in the Products tab: {missing}")
    return names


def domain(url_or_email):
    s = (url_or_email or "").strip().lower()
    if "@" in s and "/" not in s:
        s = s.split("@", 1)[1]
    s = re.sub(r"^[a-z]+://", "", s).split("/")[0].split("?")[0]
    return re.sub(r"^www\d?\.", "", s)


STOP = {"inc", "llc", "ltd", "limited", "corp", "corporation", "co", "company", "sa", "sl", "slu", "sau", "gmbh", "plc",
        "lp", "the", "and", "de", "y", "cia", "srl", "spa", "bv", "ag", "pvt", "private", "llp", "pty", "fze", "fzco", "llc"}


def norm_name(s):
    s = unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode().lower().replace("&", " and ")
    s = re.sub(r"\(.*?\)", " ", s)
    return " ".join(t for t in re.split(r"[^a-z0-9]+", s) if t and t not in STOP)
