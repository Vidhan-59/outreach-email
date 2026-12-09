"""The dashboard's HTTP handler: the page and a small JSON API.

Local (python -m outreach): listens on 127.0.0.1 only and rejects requests from other sites (Origin and Host
checks), so only this PC's browser can use it.
Online (Vercel, app.py -> web/wsgi.py): every API call needs the login cookie (auth.py), and requests from other sites are
refused (Origin must match the dashboard's own host; the cookie is SameSite=Strict).

GET  /api/health                      app id + version (used to detect an already-running app)
GET  /api/data                        all leads, columns, dropdown options, Products tab, email-finder counts
GET  /api/activity?page=1&size=50     a page of the Activity log, newest first
GET  /api/search                      lead-search status: running/progress, last result, clusters, markets
GET  /api/search/history              past searches (run-log.csv)
GET  /api/search/prompt?cluster=&market=   the research prompt for "Search with my Claude"
POST /api/update   {id, changes, label}
POST /api/action   {id, action, owner?, subject?}
POST /api/search/start  {mode: crawler|claude|emails, cluster?, market?, answer?, find_emails?}
POST /api/search/step   {id}          run the next short step of the search (the page calls it in a loop)
POST /api/search/stop
POST /api/agent/push | /api/agent/pull   optional procurement-agent sync (only when agent-sync.json exists)
GET  /api/workbook                    download the workbook (.xlsx)
POST /api/workbook                    online only: replace the workbook with an uploaded .xlsx (old one kept as backup)
POST /api/login {password} | /api/logout, GET /api/session    online only
"""
from __future__ import annotations

import datetime as dt
import json
import logging
import mimetypes
import socket
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Callable
from urllib.parse import parse_qs, urlparse

from .. import APP_ID, __version__, paths, storage
from ..crawler import emailfind, pipeline
from ..crawler import settings as search_settings
from ..integrations import agent_sync
from ..leads import LeadError, Leads
from ..search_jobs import Busy, SearchJobs
from ..workbook import MasterWorkbook, WorkbookLocked, activity_sheet, headers
from . import auth

log = logging.getLogger(__name__)
LOCAL_HOSTS = {"localhost", "127.0.0.1"}
MAX_UPLOAD = 4_000_000          # Vercel accepts request bodies up to 4.5 MB
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
PUBLIC_ROUTES = {"/api/health", "/api/login", "/api/session", "/api/logout"}


def _short(e, limit: int = 300) -> str:
    """An error message fit for the page: one line, printable, at most `limit` characters (a message that quotes
    binary data, like the workbook's bytes, would otherwise fill the screen)."""
    text = " ".join(str(e).split())
    text = "".join(ch if ch.isprintable() else "?" for ch in text)
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _where(e: BaseException) -> str:
    """' (at file.py:123 in function)' for the deepest frame of this app's own code, so an error report from the
    online dashboard points at its cause (Vercel's logs aren't always at hand). Only shown to signed-in users."""
    import traceback

    frames = [f for f in traceback.extract_tb(e.__traceback__) if "outreach" in f.filename or "lead_run" in f.filename]
    if not frames:
        return ""
    f = frames[-1]
    return f" (at {f.filename.replace(chr(92), '/').rsplit('/', 1)[-1]}:{f.lineno} in {f.name})"


class App:
    """Everything the handlers need, created once."""

    def __init__(self, store: MasterWorkbook, search: SearchJobs | None = None, port: int = 0):
        self.store, self.port = store, port
        self.search = search or SearchJobs(store)
        self.leads = Leads(store)


def make_handler(app: App | Callable[[], App], cloud: bool = False) -> type[BaseHTTPRequestHandler]:
    """`app` may be a function that builds the App on first use (online: a missing setting becomes a clear error
    on the page instead of a crash at start-up)."""
    get_app = app if callable(app) and not isinstance(app, App) else (lambda: app)

    class Handler(BaseHTTPRequestHandler):
        server_version = f"SheetalOutreach/{__version__}"

        # ---------------------------------------------------------------- plumbing
        def log_message(self, fmt, *args):  # route access logs to the app log, API calls only
            if args and "/api/" in str(args[0]):
                log.debug("%s %s", self.address_string(), fmt % args)

        def _json(self, code: int, obj) -> None:
            body = json.dumps(obj, default=str).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _body(self) -> dict:
            n = int(self.headers.get("Content-Length") or 0)
            if n > 1_000_000:
                raise LeadError("Request too large")
            data = json.loads(self.rfile.read(n) or b"{}")
            if not isinstance(data, dict):
                raise LeadError("Expected a JSON object")
            return data

        def _local_request(self) -> bool:
            host = (self.headers.get("Host") or "").rsplit(":", 1)[0].strip("[]")
            origin = self.headers.get("Origin")
            return host in LOCAL_HOSTS and (not origin or urlparse(origin).hostname in LOCAL_HOSTS)

        def _same_origin(self) -> bool:
            """Online: a browser request from another site carries that site's Origin: refuse it."""
            origin = self.headers.get("Origin")
            host = (self.headers.get("X-Forwarded-Host") or self.headers.get("Host") or "").split(",")[0].strip()
            return not origin or urlparse(origin).netloc == host

        def _client_ip(self) -> str:
            fwd = self.headers.get("X-Forwarded-For") or self.headers.get("X-Real-IP") or ""
            return fwd.split(",")[0].strip() or self.client_address[0]

        def _signed_in(self) -> bool:
            return auth.valid_token(auth.token_from(self.headers.get("Cookie")))

        def _route(self) -> tuple[str, dict]:
            """Path and query. On Vercel every /api/* call is sent to one function with the original path in
            __route (vercel.json)."""
            url = urlparse(self.path)
            query = parse_qs(url.query)
            path = query.pop("__route", [url.path])[0]
            return ("/" + path.lstrip("/")) if path else url.path, query

        def _guard(self, fn: Callable[[], None], path: str = "") -> None:
            if not cloud and not self._local_request():
                return self._json(403, {"error": "Forbidden"})
            try:
                if cloud:
                    if not self._same_origin():
                        return self._json(403, {"error": "Forbidden"})
                    auth.check_config()
                    if path not in PUBLIC_ROUTES and not self._signed_in():
                        return self._json(401, {"error": "Please log in."})
                fn()
            except auth.NotConfigured as e:
                self._json(503, {"error": f"The online dashboard is not set up yet: {_short(e)}"})
            except auth.LockedOut as e:
                self._json(429, {"error": _short(e)})
            except WorkbookLocked as e:
                self._json(423, {"error": _short(e)})
            except KeyError as e:
                self._json(404, {"error": _short(str(e).strip("'\""))})
            except (LeadError, ValueError, pipeline.SearchError) as e:
                self._json(400, {"error": _short(e)})
            except Exception as e:  # noqa: BLE001
                log.exception("Request failed: %s", self.path)
                self._json(500, {"error": f"{type(e).__name__}: {_short(e)}{_where(e)}"})

        # ---------------------------------------------------------------- routes
        def do_GET(self):  # noqa: N802
            path, query = self._route()
            num = lambda k, d: int(query[k][0]) if query.get(k, [""])[0].isdigit() else d  # noqa: E731
            routes = {
                "/api/health": lambda: self._json(200, {"app": APP_ID, "version": __version__}),
                "/api/session": lambda: self._json(200, {"signed_in": not cloud or self._signed_in(), "cloud": cloud}),
                "/api/data": self._data,
                "/api/activity": lambda: self._json(200, get_app().leads.activity(num("page", 1), num("size", 50))),
                "/api/search": lambda: self._json(200, get_app().search.status()),
                "/api/search/prompt": lambda: self._json(200, get_app().search.claude_prompt(
                    (query.get("cluster") or [None])[0], (query.get("market") or [None])[0])),
                "/api/search/history": lambda: self._json(200, {"runs": pipeline.run_history()[::-1]}),
                "/api/workbook": self._download,
            }
            if path in routes:
                return self._guard(routes[path], path)
            if path.startswith("/api/"):
                return self._json(404, {"error": "Not found"})
            return self._static(path)

        def do_POST(self):  # noqa: N802
            path, _ = self._route()
            routes = {
                "/api/update": self._update,
                "/api/action": self._action,
                "/api/search/start": self._search_start,
                "/api/search/step": self._search_step,
                "/api/search/stop": lambda: self._json(200, {"job": get_app().search.stop()}),
                "/api/agent/push": self._agent_push,
                "/api/agent/pull": self._agent_pull,
            }
            if cloud:
                routes.update({"/api/login": self._login, "/api/logout": self._logout, "/api/workbook": self._upload})
            if path not in routes:
                return self._json(404, {"error": "Not found"})
            return self._guard(routes[path], path)

        def _data(self):
            app = get_app()
            columns, rows = app.leads.all()
            self._json(200, {
                "columns": columns, "rows": rows, "options": app.leads.options(), "products": app.leads.products(),
                "file": "Online workbook (Neon)" if storage.cloud() else str(app.store.path),
                "modified": app.store.modified().strftime("%d %b %Y, %H:%M"), "cloud": cloud,
                "today": dt.date.today().isoformat(), "agent": agent_sync.config() is not None,
                "email_finder": emailfind.overview(rows, search_settings.load()),
            })

        def _update(self):
            d = self._body()
            self._json(200, {"lead": get_app().leads.update(d["id"], d.get("changes") or {}, d.get("label") or "Edited")})

        def _action(self):
            d = self._body()
            self._json(200, {"lead": get_app().leads.act(d["id"], d["action"], d)})

        def _search_start(self):
            d = self._body()
            job = get_app().search.start(str(d.get("mode") or "crawler"), d.get("cluster"), d.get("market"),
                                         d.get("answer"), bool(d.get("find_emails", True)))
            self._json(202, {"job": job})

        def _search_step(self):
            d = self._body()
            try:
                self._json(200, {"job": get_app().search.step(str(d.get("id") or ""))})
            except Busy:
                self._json(409, {"busy": True})

        def _agent_push(self):
            _, rows = get_app().leads.all()
            self._json(200, agent_sync.push(rows))

        def _agent_pull(self):
            payload = agent_sync.fetch_contacts()
            summary = get_app().store.edit(lambda wb: agent_sync.apply_pull(wb, payload, headers, activity_sheet))
            self._json(200, summary)

        # ---------------------------------------------------------------- workbook file and login
        def _download(self):
            body = get_app().store.download()
            self.send_response(200)
            self.send_header("Content-Type", XLSX)
            self.send_header("Content-Disposition",
                             f'attachment; filename="outreach-master-{dt.date.today().isoformat()}.xlsx"')
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _upload(self):
            n = int(self.headers.get("Content-Length") or 0)
            if not 0 < n <= MAX_UPLOAD:
                raise LeadError("Upload an .xlsx file of up to 4 MB.")
            data = self.rfile.read(n)
            if not data.startswith(b"PK"):
                raise LeadError("That is not an Excel (.xlsx) file.")
            app = get_app()
            app.store.replace(data)
            _, rows = app.leads.all()
            self._json(200, {"ok": True, "rows": len(rows)})

        def _login(self):
            d = self._body()
            token = auth.login(str(d.get("password") or ""), self._client_ip())
            if not token:
                return self._json(401, {"error": "Wrong password."})
            body = json.dumps({"ok": True}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Set-Cookie", auth.cookie_header(token))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _logout(self):
            body = b'{"ok": true}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Set-Cookie", auth.cookie_header("", max_age=0))
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _static(self, path: str):
            rel = "index.html" if path in ("/", "") else path.lstrip("/")
            f = (paths.STATIC / rel).resolve()
            if paths.STATIC not in f.parents or not f.is_file():
                self.send_response(404)
                self.end_headers()
                return
            body = f.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", (mimetypes.guess_type(f.name)[0] or "application/octet-stream") + "; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    return Handler


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    # On Windows SO_REUSEADDR lets a second process bind the same port, so two copies of the app could run at once
    # (two apps working on one workbook). Bind exclusively instead: a second copy fails to start.
    allow_reuse_address = sys.platform != "win32"

    def server_bind(self):
        if sys.platform == "win32" and hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


def serve(app: App) -> ThreadingHTTPServer:
    return _Server(("127.0.0.1", app.port), make_handler(app))
