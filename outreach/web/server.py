"""Local HTTP server: serves the dashboard page and a small JSON API. Listens on 127.0.0.1 only and rejects
requests from other sites (Origin and Host checks), so only this PC's browser can use it.

GET  /api/health                      app id + version (used to detect an already-running app)
GET  /api/data                        all leads, columns, dropdown options, email-finder counts
GET  /api/activity?page=1&size=50     a page of the Activity log, newest first
GET  /api/search                      lead-search status: running/progress, last result, next run, clusters
GET  /api/search/history              past searches (run-log.csv)
POST /api/update   {id, changes, label}
POST /api/action   {id, action, owner?, subject?}
POST /api/search/run                  start a lead search now
POST /api/agent/push | /api/agent/pull   optional procurement-agent sync (only when agent-sync.json exists)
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

from .. import APP_ID, __version__, paths
from ..crawler import emailfind, pipeline
from ..crawler import settings as search_settings
from ..integrations import agent_sync
from ..leads import LeadError, Leads
from ..scheduler import SearchScheduler
from ..workbook import MasterWorkbook, WorkbookLocked, activity_sheet, headers

log = logging.getLogger(__name__)
LOCAL_HOSTS = {"localhost", "127.0.0.1"}


class App:
    """Everything the handlers need, created once."""

    def __init__(self, store: MasterWorkbook, scheduler: SearchScheduler, port: int):
        self.store, self.scheduler, self.port = store, scheduler, port
        self.leads = Leads(store)


def make_handler(app: App) -> type[BaseHTTPRequestHandler]:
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

        def _guard(self, fn: Callable[[], None]) -> None:
            if not self._local_request():
                return self._json(403, {"error": "Forbidden"})
            try:
                fn()
            except WorkbookLocked as e:
                self._json(423, {"error": str(e)})
            except KeyError as e:
                self._json(404, {"error": str(e).strip("'\"")})
            except (LeadError, ValueError, pipeline.SearchError) as e:
                self._json(400, {"error": str(e)})
            except Exception as e:  # noqa: BLE001
                log.exception("Request failed: %s", self.path)
                self._json(500, {"error": f"{type(e).__name__}: {e}"})

        # ---------------------------------------------------------------- routes
        def do_GET(self):  # noqa: N802
            url = urlparse(self.path)
            path, query = url.path, parse_qs(url.query)
            num = lambda k, d: int(query[k][0]) if query.get(k, [""])[0].isdigit() else d  # noqa: E731
            routes = {
                "/api/health": lambda: self._json(200, {"app": APP_ID, "version": __version__}),
                "/api/data": self._data,
                "/api/activity": lambda: self._json(200, app.leads.activity(num("page", 1), num("size", 50))),
                "/api/search": lambda: self._json(200, app.scheduler.status()),
                "/api/search/history": lambda: self._json(200, {"runs": pipeline.run_history()[::-1]}),
            }
            if path in routes:
                return self._guard(routes[path])
            return self._static(path)

        def do_POST(self):  # noqa: N802
            path = urlparse(self.path).path
            routes = {
                "/api/update": self._update,
                "/api/action": self._action,
                "/api/search/run": self._search_run,
                "/api/agent/push": self._agent_push,
                "/api/agent/pull": self._agent_pull,
            }
            if path not in routes:
                return self._json(404, {"error": "Not found"})
            return self._guard(routes[path])

        def _data(self):
            columns, rows = app.leads.all()
            self._json(200, {
                "columns": columns, "rows": rows, "options": app.leads.options(),
                "file": str(app.store.path), "modified": app.store.modified().strftime("%d %b %Y, %H:%M"),
                "today": dt.date.today().isoformat(), "agent": agent_sync.config() is not None,
                "email_finder": emailfind.overview(rows, search_settings.load()),
            })

        def _update(self):
            d = self._body()
            self._json(200, {"lead": app.leads.update(d["id"], d.get("changes") or {}, d.get("label") or "Edited")})

        def _action(self):
            d = self._body()
            self._json(200, {"lead": app.leads.act(d["id"], d["action"], d)})

        def _search_run(self):
            started = app.scheduler.run_now(reason="manual")
            self._json(202 if started else 409, {"started": started, **app.scheduler.status()})

        def _agent_push(self):
            _, rows = app.leads.all()
            self._json(200, agent_sync.push(rows))

        def _agent_pull(self):
            payload = agent_sync.fetch_contacts()
            summary = app.store.edit(lambda wb: agent_sync.apply_pull(wb, payload, headers, activity_sheet))
            self._json(200, summary)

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
    # (two schedulers). Bind exclusively instead: a second copy fails to start.
    allow_reuse_address = sys.platform != "win32"

    def server_bind(self):
        if sys.platform == "win32" and hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


def serve(app: App) -> ThreadingHTTPServer:
    return _Server(("127.0.0.1", app.port), make_handler(app))
