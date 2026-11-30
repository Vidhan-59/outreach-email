"""The online dashboard as one WSGI app (Vercel's Python preset sends every request, page and API, to `app`).

It reuses the same request handler as the PC app (server.make_handler), fed from the WSGI request and turned back
into a WSGI response, so the PC app and the online one share every route and rule.
"""
from __future__ import annotations

import io
import threading
from urllib.parse import quote

from .server import App, make_handler

HOP_BY_HOP = {"connection", "keep-alive", "transfer-encoding", "te", "trailer", "upgrade", "proxy-authenticate",
              "proxy-authorization"}
MAX_BODY = 5_000_000

_app: App | None = None
_lock = threading.Lock()


def _get_app() -> App:
    """Built on first use, so a missing setting shows as a message on the page rather than a crash."""
    global _app
    with _lock:
        if _app is None:
            from ..workbook import CloudWorkbook

            _app = App(CloudWorkbook())
        return _app


def wsgi_app(handler_cls):
    """A WSGI callable around a BaseHTTPRequestHandler subclass."""

    class Adapter(handler_cls):
        def __init__(self, raw: bytes, client: tuple):          # noqa: D401 - no socket: buffers instead
            self.rfile, self.wfile = io.BytesIO(raw), io.BytesIO()
            self.client_address, self.server = client, None
            self.handle_one_request()

    def app(environ, start_response):
        path = quote(environ.get("PATH_INFO", "/").encode("latin-1"), safe="/:@!$&'()*+,;=-._~%")
        query = environ.get("QUERY_STRING", "")
        target = path + ("?" + query if query else "")
        length = int(environ.get("CONTENT_LENGTH") or 0)
        body = environ["wsgi.input"].read(min(length, MAX_BODY)) if length > 0 else b""
        headers = [f"Host: {environ.get('HTTP_HOST') or environ.get('SERVER_NAME', 'localhost')}"]
        if environ.get("CONTENT_TYPE"):
            headers.append(f"Content-Type: {environ['CONTENT_TYPE']}")
        headers.append(f"Content-Length: {len(body)}")
        for key, value in environ.items():
            if key.startswith("HTTP_") and key not in ("HTTP_HOST", "HTTP_CONTENT_LENGTH", "HTTP_CONTENT_TYPE"):
                headers.append(f"{key[5:].replace('_', '-').title()}: {value}")
        raw = (f"{environ.get('REQUEST_METHOD', 'GET')} {target} HTTP/1.1\r\n" + "\r\n".join(headers)
               + "\r\n\r\n").encode("latin-1") + body
        handler = Adapter(raw, (environ.get("REMOTE_ADDR") or "0.0.0.0", 0))
        head, _, payload = handler.wfile.getvalue().partition(b"\r\n\r\n")
        lines = head.decode("latin-1").split("\r\n")
        status = lines[0].split(" ", 1)[1] if lines and " " in lines[0] else "500 Internal Server Error"
        out = []
        for line in lines[1:]:
            name, _, value = line.partition(":")
            if name and name.strip().lower() not in HOP_BY_HOP:
                out.append((name.strip(), value.strip()))
        start_response(status, out)
        return [payload]

    return app


app = wsgi_app(make_handler(_get_app, cloud=True))
