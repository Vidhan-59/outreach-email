"""Where the app keeps its records.

Local (the PC app, default): the Excel workbook and data/runs/*.json|csv files in the data folder.
Online (OUTREACH_STORAGE=postgres + DATABASE_URL: the Vercel dashboard, and the office PC once switched with
"python -m outreach go-online"): the same files, kept in Neon Postgres as versioned blobs. The workbook is still a real .xlsx (same columns, same rules,
downloadable from the dashboard); every save is checked against the version it was loaded from, so two writers
can't overwrite each other, and the previous version is kept as a backup.
"""
from __future__ import annotations

import datetime as dt
import logging
import os
import ssl
import threading
from pathlib import Path
from urllib.parse import unquote, urlparse

from .fileutil import write_text_atomic

log = logging.getLogger(__name__)

WORKBOOK_BLOB = "outreach-master.xlsx"
RUNS_PREFIX = "runs/"
BACKUPS_KEEP = 60               # newest backups kept, plus the first of each day for BACKUPS_KEEP_DAYS days
BACKUPS_KEEP_DAYS = 30


def cloud() -> bool:
    return os.environ.get("OUTREACH_STORAGE", "").strip().lower() == "postgres"


# --------------------------------------------------------------------------- blob stores
class Blob:
    __slots__ = ("data", "version", "updated")

    def __init__(self, data: bytes | None, version: int, updated: dt.datetime):
        self.data, self.version, self.updated = data, version, updated


class MemoryBlobStore:
    """Same interface as PgBlobStore, in memory (tests)."""

    def __init__(self):
        self._blobs: dict[str, Blob] = {}
        self.backups: list[tuple[str, bytes]] = []
        self._lock = threading.Lock()

    def meta(self, name: str) -> Blob | None:
        b = self._blobs.get(name)
        return Blob(None, b.version, b.updated) if b else None

    def get(self, name: str) -> Blob | None:
        return self._blobs.get(name)

    def put(self, name: str, data: bytes, expect: int | None = None) -> int | None:
        """Stores data. With `expect`, only if the stored version is still `expect` (0 = must not exist yet).
        Returns the new version, or None when someone else saved first."""
        with self._lock:
            cur = self._blobs.get(name)
            if expect is not None and (cur.version if cur else 0) != expect:
                return None
            version = (cur.version if cur else 0) + 1
            self._blobs[name] = Blob(bytes(data), version, dt.datetime.now(dt.timezone.utc))
            return version

    def delete(self, name: str) -> None:
        self._blobs.pop(name, None)

    def backup(self, name: str, data: bytes) -> None:
        self.backups.append((name, bytes(data)))
        del self.backups[:-BACKUPS_KEEP]

    def names(self, prefix: str = "") -> list[str]:
        return sorted(n for n in self._blobs if n.startswith(prefix))


class PgBlobStore:
    """Blobs in Neon Postgres (pure-Python driver pg8000: works on Vercel, GitHub Actions and Windows)."""

    SCHEMA = (
        "CREATE TABLE IF NOT EXISTS outreach_blobs (name text PRIMARY KEY, data bytea NOT NULL, "
        "version bigint NOT NULL, updated_at timestamptz NOT NULL DEFAULT now())",
        "CREATE TABLE IF NOT EXISTS outreach_backups (id bigserial PRIMARY KEY, name text NOT NULL, "
        "data bytea NOT NULL, created_at timestamptz NOT NULL DEFAULT now())",
        "CREATE INDEX IF NOT EXISTS outreach_backups_name ON outreach_backups (name, id)",
    )

    def __init__(self, url: str):
        self.url = url
        self._conn = None
        self._lock = threading.Lock()
        self._ready = False

    def _connect(self):
        import pg8000.native

        u = urlparse(self.url)
        return pg8000.native.Connection(
            user=unquote(u.username or ""), password=unquote(u.password or ""), host=u.hostname,
            port=u.port or 5432, database=(u.path or "/").lstrip("/") or "neondb",
            ssl_context=ssl.create_default_context(), timeout=30, application_name="sheetal-outreach")

    def _run(self, sql: str, **params):
        """Runs one statement; reconnects once if the connection was dropped (Neon suspends idle computes)."""
        with self._lock:
            for attempt in (1, 2):
                try:
                    if self._conn is None:
                        self._conn = self._connect()
                    if not self._ready:
                        for stmt in self.SCHEMA:
                            self._conn.run(stmt)
                        self._ready = True
                    return self._conn.run(sql, **params)
                except Exception as e:  # noqa: BLE001 - driver/network errors: one fresh connection, then give up
                    if attempt == 2 or not _retryable(e):
                        raise
                    log.info("Database connection lost (%s); reconnecting", type(e).__name__)
                    self.close()

    def close(self) -> None:
        try:
            if self._conn is not None:
                self._conn.close()
        except Exception:  # noqa: BLE001
            pass
        self._conn = None

    def meta(self, name: str) -> Blob | None:
        rows = self._run("SELECT version, updated_at FROM outreach_blobs WHERE name = :n", n=name)
        return Blob(None, rows[0][0], rows[0][1]) if rows else None

    def get(self, name: str) -> Blob | None:
        rows = self._run("SELECT data, version, updated_at FROM outreach_blobs WHERE name = :n", n=name)
        return Blob(bytes(rows[0][0]), rows[0][1], rows[0][2]) if rows else None

    def put(self, name: str, data: bytes, expect: int | None = None) -> int | None:
        if expect is None:
            rows = self._run(
                "INSERT INTO outreach_blobs (name, data, version) VALUES (:n, :d, 1) ON CONFLICT (name) DO UPDATE "
                "SET data = EXCLUDED.data, version = outreach_blobs.version + 1, updated_at = now() RETURNING version",
                n=name, d=bytes(data))
        elif expect == 0:
            rows = self._run("INSERT INTO outreach_blobs (name, data, version) VALUES (:n, :d, 1) "
                             "ON CONFLICT (name) DO NOTHING RETURNING version", n=name, d=bytes(data))
        else:
            rows = self._run("UPDATE outreach_blobs SET data = :d, version = version + 1, updated_at = now() "
                             "WHERE name = :n AND version = :v RETURNING version", n=name, d=bytes(data), v=expect)
        return rows[0][0] if rows else None

    def delete(self, name: str) -> None:
        self._run("DELETE FROM outreach_blobs WHERE name = :n", n=name)

    def backup(self, name: str, data: bytes) -> None:
        self._run("INSERT INTO outreach_backups (name, data) VALUES (:n, :d)", n=name, d=bytes(data))
        self._run(
            "DELETE FROM outreach_backups WHERE name = :n "
            "AND id NOT IN (SELECT id FROM outreach_backups WHERE name = :n ORDER BY id DESC LIMIT :keep) "
            "AND id NOT IN (SELECT min(id) FROM outreach_backups WHERE name = :n "
            "  AND created_at > now() - make_interval(days => :days) GROUP BY (created_at AT TIME ZONE 'Asia/Kolkata')::date)",
            n=name, keep=BACKUPS_KEEP, days=BACKUPS_KEEP_DAYS)

    def names(self, prefix: str = "") -> list[str]:
        rows = self._run("SELECT name FROM outreach_blobs WHERE name LIKE :p ORDER BY name",
                         p=prefix.replace("%", r"\%").replace("_", r"\_") + "%")
        return [r[0] for r in rows]


def _retryable(e: Exception) -> bool:
    name = type(e).__name__
    return isinstance(e, (OSError, ConnectionError)) or name in ("InterfaceError", "SSLError")


_store = None
_store_lock = threading.Lock()


# Vercel's Neon integration ("Connect Database") sets these; any one is enough.
URL_NAMES = ("DATABASE_URL", "POSTGRES_URL", "DATABASE_URL_UNPOOLED", "POSTGRES_URL_NON_POOLING")


def database_url() -> str:
    for name in URL_NAMES:
        url = os.environ.get(name, "").strip()
        if url:
            return url
    raise RuntimeError("No database is connected: in Vercel, open Storage and connect the Neon database "
                       "(or add DATABASE_URL in Settings > Environment Variables).")


def blobs():
    """The shared blob store for this process."""
    global _store
    with _store_lock:
        if _store is None:
            _store = PgBlobStore(database_url())
        return _store


def use_store(store) -> None:
    """Swaps the blob store (tests)."""
    global _store
    with _store_lock:
        _store = store


# --------------------------------------------------------------------------- text records (state, run log, run files)
def _key(path: Path) -> str:
    return RUNS_PREFIX + Path(path).name


def read_text(path: Path) -> str | None:
    """The record's text, or None if it doesn't exist. A leading BOM (Excel) is dropped."""
    if cloud():
        b = blobs().get(_key(path))
        text = b.data.decode("utf-8") if b else None
    else:
        path = Path(path)
        text = path.read_text(encoding="utf-8") if path.exists() else None
    return text.lstrip("﻿") if text is not None else None


def write_text(path: Path, text: str) -> None:
    if cloud():
        blobs().put(_key(path), text.encode("utf-8"))
    else:
        write_text_atomic(Path(path), text)


def exists(path: Path) -> bool:
    if cloud():
        return blobs().meta(_key(path)) is not None
    return Path(path).exists()


def delete(path: Path) -> None:
    if cloud():
        blobs().delete(_key(path))
    else:
        Path(path).unlink(missing_ok=True)


# --------------------------------------------------------------------------- moving the local data online
def upload_local_data(store, workbook: Path, runs: Path, force: bool = False) -> dict:
    """Copies the local workbook and data/runs records into the blob store. The online workbook is replaced only
    with force (its current version is kept as a backup)."""
    out = {"workbook": "kept (already online; use --force to replace it)", "records": 0}
    data = Path(workbook).read_bytes()
    current = store.get(WORKBOOK_BLOB)
    if current is None:
        store.put(WORKBOOK_BLOB, data, expect=0)
        out["workbook"] = f"uploaded ({len(data) // 1024} KB)"
    elif force:
        store.backup(WORKBOOK_BLOB, current.data)
        store.put(WORKBOOK_BLOB, data)
        out["workbook"] = f"replaced ({len(data) // 1024} KB; the previous online copy is kept as a backup)"
    for f in sorted(Path(runs).glob("*")):
        if f.is_file() and f.suffix in (".json", ".csv") and not f.name.endswith(".tmp"):
            store.put(RUNS_PREFIX + f.name, f.read_bytes())
            out["records"] += 1
    return out
