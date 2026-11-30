"""The online version (Vercel dashboard + GitHub Actions search, records in Neon), tested against an in-memory
blob store and a real local HTTP server running the cloud handler. No network, no database."""
import datetime as dt
import http.client
import io
import json
import os
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from openpyxl import load_workbook

from outreach import storage
from outreach.crawler import pipeline
from outreach.leads import Leads
from outreach.web import auth
from outreach.web.server import App, make_handler
from outreach.workbook import CloudWorkbook, MasterWorkbook
from tests.test_leads_and_workbook import make_workbook

PASSWORD = "correct horse battery"
ENV = {"OUTREACH_STORAGE": "postgres", "SESSION_SECRET": "s" * 40,
       "DASHBOARD_PASSWORD_HASH": auth.hash_password(PASSWORD, iterations=1000)}


class CloudCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        local = self.dir / "local.xlsx"
        make_workbook(local)
        self.blobs = storage.MemoryBlobStore()
        self.blobs.put(storage.WORKBOOK_BLOB, local.read_bytes(), expect=0)
        self.patches = [mock.patch.dict(os.environ, ENV), mock.patch.object(storage, "_store", self.blobs)]
        for p in self.patches:
            p.start()
        self.store = CloudWorkbook(self.blobs, cache=self.dir / "cache" / "outreach-master.xlsx")

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()
        self.tmp.cleanup()


class CloudWorkbookTest(CloudCase):
    def test_edit_saves_a_new_version_and_keeps_a_backup(self):
        Leads(self.store).update("SA-001", {"Notes": "called"}, "Note")
        self.assertEqual(self.blobs.meta(storage.WORKBOOK_BLOB).version, 2)
        self.assertEqual(len(self.blobs.backups), 1)
        # another instance (another Vercel function) sees the change
        other = CloudWorkbook(self.blobs, cache=self.dir / "other" / "outreach-master.xlsx")
        self.assertEqual(Leads(other).get("SA-001")["Notes"], "called")

    def test_concurrent_save_is_applied_again_on_the_newer_copy(self):
        other = CloudWorkbook(self.blobs, cache=self.dir / "other" / "outreach-master.xlsx")
        real_put = self.blobs.put
        calls = []

        def put(name, data, expect=None):
            if not calls:                       # someone else saves first, between our load and our save
                calls.append(1)
                Leads(other).update("SA-002", {"Notes": "theirs"}, "Note")
            return real_put(name, data, expect)

        with mock.patch.object(self.blobs, "put", side_effect=put):
            Leads(self.store).update("SA-001", {"Notes": "mine"}, "Note")
        fresh = Leads(CloudWorkbook(self.blobs, cache=self.dir / "x" / "m.xlsx"))
        self.assertEqual((fresh.get("SA-001")["Notes"], fresh.get("SA-002")["Notes"]), ("mine", "theirs"))

    def test_download_and_upload(self):
        data = self.store.download()
        self.assertTrue(data.startswith(b"PK"))
        wb = load_workbook(io.BytesIO(data))
        ws = wb["Mailing List"]
        col = {c.value: c.column for c in ws[1]}
        ws.cell(2, col["Notes"]).value = "edited in Excel"
        buf = io.BytesIO()
        wb.save(buf)
        self.store.replace(buf.getvalue())
        self.assertEqual(Leads(self.store).all()[1][0]["Notes"], "edited in Excel")
        self.assertGreaterEqual(len(self.blobs.backups), 1)

    def test_upload_of_another_spreadsheet_is_refused(self):
        from openpyxl import Workbook
        buf = io.BytesIO()
        Workbook().save(buf)
        with self.assertRaises(ValueError):
            self.store.replace(buf.getvalue())
        self.assertEqual(self.blobs.meta(storage.WORKBOOK_BLOB).version, 1)


class CloudRecordsTest(CloudCase):
    def test_state_and_history_live_in_the_store(self):
        pipeline.save_state({"last_run": "2026-11-30"})
        self.assertEqual(pipeline.load_state()["last_run"], "2026-11-30")
        self.assertIn("runs/daily-state.json", self.blobs.names("runs/"))
        self.blobs.put("runs/run-log.csv", "﻿date,cluster\n2026-11-01,C01\n".encode())
        pipeline._append_history({"date": "2026-11-30", "cluster": "C02"})
        self.assertEqual([r["cluster"] for r in pipeline.run_history()], ["C01", "C02"])

    def test_upload_local_data(self):
        runs = self.dir / "runs"
        runs.mkdir()
        (runs / "daily-state.json").write_text('{"last_run": "x"}', encoding="utf-8")
        (runs / "notes.txt").write_text("not a record", encoding="utf-8")
        target = storage.MemoryBlobStore()
        local = self.dir / "local.xlsx"
        out = storage.upload_local_data(target, local, runs)
        self.assertTrue(out["workbook"].startswith("uploaded"))
        self.assertEqual(target.names("runs/"), ["runs/daily-state.json"])
        self.assertTrue(storage.upload_local_data(target, local, runs)["workbook"].startswith("kept"))
        self.assertTrue(storage.upload_local_data(target, local, runs, force=True)["workbook"].startswith("replaced"))


class AuthTest(unittest.TestCase):
    def setUp(self):
        self.env = mock.patch.dict(os.environ, ENV)
        self.env.start()

    def tearDown(self):
        self.env.stop()

    def test_password_hash(self):
        stored = ENV["DASHBOARD_PASSWORD_HASH"]
        self.assertTrue(auth.verify_password(PASSWORD, stored))
        self.assertFalse(auth.verify_password("wrong", stored))
        self.assertFalse(auth.verify_password(PASSWORD, "garbage"))

    def test_tokens(self):
        token = auth.make_token()
        self.assertTrue(auth.valid_token(token))
        self.assertFalse(auth.valid_token(token[:-2] + "xx"))
        self.assertFalse(auth.valid_token(token, now=dt.datetime.now().timestamp() + 31 * 86400))
        with mock.patch.dict(os.environ, {"SESSION_SECRET": "t" * 40}):
            self.assertFalse(auth.valid_token(token))

    def test_not_configured_fails_closed(self):
        with mock.patch.dict(os.environ, {"SESSION_SECRET": "short"}):
            with self.assertRaises(auth.NotConfigured):
                auth.check_config()


class CloudServerTest(CloudCase):
    def setUp(self):
        super().setUp()
        app = App(self.store)
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(lambda: app, cloud=True))
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.port = self.httpd.server_address[1]

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        super().tearDown()

    def call(self, method, path, body=None, headers=None, raw=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
        conn.request(method, path, body=data, headers={"Content-Type": "application/json", **(headers or {})})
        res = conn.getresponse()
        payload = res.read()
        conn.close()
        return res.status, res.getheader("Set-Cookie"), payload

    def login(self):
        status, cookie, _ = self.call("POST", "/api/login", {"password": PASSWORD})
        self.assertEqual(status, 200)
        self.assertIn("HttpOnly", cookie)
        self.assertIn("SameSite=Strict", cookie)
        return {"Cookie": cookie.split(";")[0]}

    def test_everything_needs_the_login(self):
        for path in ("/api/data", "/api/activity", "/api/search", "/api/workbook", "/api/search/history"):
            with self.subTest(path=path):
                self.assertEqual(self.call("GET", path)[0], 401)
        self.assertEqual(self.call("POST", "/api/action", {"id": "SA-001", "action": "sent"})[0], 401)
        self.assertEqual(json.loads(self.call("GET", "/api/session")[2]), {"signed_in": False, "cloud": True})

    def test_wrong_password_then_lockout(self):
        for _ in range(auth.MAX_FAILURES):
            self.assertEqual(self.call("POST", "/api/login", {"password": "nope"})[0], 401)
        self.assertEqual(self.call("POST", "/api/login", {"password": PASSWORD})[0], 429)

    def test_signed_in_use(self):
        h = self.login()
        status, _, body = self.call("GET", "/api/data", headers=h)
        data = json.loads(body)
        self.assertEqual((status, data["cloud"]), (200, True))
        status, _, body = self.call("POST", "/api/update", {"id": "SA-001", "changes": {"Notes": "online"}}, headers=h)
        self.assertEqual(status, 200)
        status, _, body = self.call("GET", "/api/workbook", headers=h)
        self.assertTrue(body.startswith(b"PK"))
        # Vercel sends every /api/* call to one function, with the path in __route
        status, _, body = self.call("GET", "/api/index?__route=/api/activity&page=1", headers=h)
        self.assertEqual((status, json.loads(body)["total"] >= 1), (200, True))

    def test_other_sites_are_refused(self):
        h = self.login()
        status, _, _ = self.call("POST", "/api/update", {"id": "SA-001", "changes": {"Notes": "x"}},
                                 headers={**h, "Origin": "https://evil.example"})
        self.assertEqual(status, 403)
        status, _, _ = self.call("POST", "/api/update", {"id": "SA-001", "changes": {"Notes": "x"}},
                                 headers={**h, "Origin": f"http://127.0.0.1:{self.port}"})
        self.assertEqual(status, 200)

    def test_upload_refuses_non_excel(self):
        h = self.login()
        status, _, body = self.call("POST", "/api/workbook", raw=b"hello", headers={**h, "Content-Type": "text/plain"})
        self.assertEqual(status, 400)

    def test_not_configured(self):
        with mock.patch.dict(os.environ, {"DASHBOARD_PASSWORD_HASH": ""}):
            self.assertEqual(self.call("GET", "/api/data")[0], 503)


class WsgiEntryTest(CloudCase):
    """app.py / web/wsgi.py: what Vercel's Python preset runs (page and API through one WSGI app)."""

    def call(self, app, method, path, body=b"", headers=None):
        from wsgiref.util import setup_testing_defaults
        environ = {"REQUEST_METHOD": method, "PATH_INFO": path.split("?")[0],
                   "QUERY_STRING": path.split("?")[1] if "?" in path else "", "wsgi.input": io.BytesIO(body),
                   "CONTENT_LENGTH": str(len(body)), "CONTENT_TYPE": "application/json", "HTTP_HOST": "dash.example"}
        environ.update({"HTTP_" + k.upper().replace("-", "_"): v for k, v in (headers or {}).items()})
        setup_testing_defaults(environ)
        seen = {}
        out = b"".join(app(environ, lambda status, hdrs: seen.update(status=status, headers=dict(hdrs))))
        return int(seen["status"].split()[0]), seen["headers"], out

    def test_page_login_and_api(self):
        from outreach.web.wsgi import wsgi_app
        application = App(self.store)
        app = wsgi_app(make_handler(lambda: application, cloud=True))
        status, headers, body = self.call(app, "GET", "/")
        self.assertEqual(status, 200)
        self.assertIn(b"login-form", body)
        self.assertEqual(self.call(app, "GET", "/api/data")[0], 401)
        status, headers, _ = self.call(app, "POST", "/api/login", json.dumps({"password": PASSWORD}).encode())
        self.assertEqual(status, 200)
        cookie = headers["Set-Cookie"].split(";")[0]
        status, _, body = self.call(app, "GET", "/api/activity?page=1&size=5", headers={"Cookie": cookie})
        self.assertEqual((status, json.loads(body)["size"]), (200, 5))
        self.assertNotIn("Connection", headers)                   # no hop-by-hop headers in a WSGI response


class DirectConnectionTest(unittest.TestCase):
    """Neon's pooler mixed up concurrent queries' answers (pg8000 sends a query in several round trips)."""

    def test_pooled_address_becomes_direct(self):
        pooled = "postgresql://u:p@ep-cool-1234-pooler.ap-southeast-1.aws.neon.tech/neondb?sslmode=require"
        self.assertEqual(storage.direct_url(pooled),
                         "postgresql://u:p@ep-cool-1234.ap-southeast-1.aws.neon.tech/neondb?sslmode=require")
        self.assertEqual(storage.direct_url("postgresql://u:p@db.example/x"), "postgresql://u:p@db.example/x")
        self.assertNotIn("-pooler", storage.PgBlobStore(pooled).url)

    def test_unexpected_answer_is_refused_and_the_connection_dropped(self):
        st = storage.PgBlobStore("postgresql://u:p@db.example/x")
        conn = mock.Mock()
        conn.run.return_value = [[b"PK", 3]]             # someone else's answer: bytes where an int belongs
        st._conn, st._ready = conn, True
        with self.assertRaises(storage.StoreError):
            st.meta("outreach-master.xlsx")
        self.assertIsNone(st._conn)

    def test_unexpected_answer_never_reaches_the_page_in_full(self):
        from outreach.web.server import _short
        self.assertLessEqual(len(_short(ValueError("x" * 5000))), 300)
        self.assertNotIn(chr(0), _short(ValueError("a" + chr(0) + "b")))


class OnlineFoldersTest(unittest.TestCase):
    def test_lead_run_helpers_use_the_apps_writable_folder(self):
        """On Vercel only the temp folder is writable: the shared /lead-run helpers (sanctions cache, workbook copy)
        must use the app's online data folder, not the read-only project folder (Errno 30 on /var/task/data)."""
        import subprocess
        import sys
        code = ("import os; os.environ['OUTREACH_STORAGE'] = 'postgres'; "
                "from outreach import paths; from outreach.crawler import leadrun; import common, finalize; "
                "print(common.DATA == paths.DATA, common.CACHE.parent == paths.DATA, "
                "str(common.MASTER) == str(paths.MASTER))")
        env = {k: v for k, v in os.environ.items() if k not in ("OUTREACH_DATA", "OUTREACH_XLSX", "LEAD_RUN_DATA")}
        out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=env,
                             cwd=str(Path(__file__).resolve().parent.parent))
        self.assertEqual(out.stdout.strip(), "True True True", out.stderr[-500:])


class SimpleSetupTest(CloudCase):
    """Vercel needs only the database and DASHBOARD_PASSWORD: no session secret, no hash."""

    def test_plain_password_and_key_kept_in_the_database(self):
        with mock.patch.dict(os.environ, {"DASHBOARD_PASSWORD": "office-pass-1", "DASHBOARD_PASSWORD_HASH": "",
                                          "SESSION_SECRET": ""}):
            auth._db_secret = None
            auth.check_config()
            token = auth.login("office-pass-1", "1.2.3.4")
            self.assertTrue(auth.valid_token(token))
            self.assertIsNone(auth.login("wrong", "1.2.3.4"))
            self.assertIn(auth.SECRET_BLOB, self.blobs.names("auth/"))
            auth._db_secret = None                               # another Vercel instance: same key
            self.assertTrue(auth.valid_token(token))
        auth._db_secret = None

    def test_missing_password_is_a_clear_message(self):
        with mock.patch.dict(os.environ, {"DASHBOARD_PASSWORD": "", "DASHBOARD_PASSWORD_HASH": ""}):
            with self.assertRaises(auth.NotConfigured) as e:
                auth.check_config()
        self.assertIn("DASHBOARD_PASSWORD", str(e.exception))

    def test_vercel_database_names(self):
        with mock.patch.dict(os.environ, {"DATABASE_URL": "", "POSTGRES_URL": "postgresql://u:p@h/db"}):
            self.assertEqual(storage.database_url(), "postgresql://u:p@h/db")


class LocalModeUnchangedTest(unittest.TestCase):
    def test_local_store_is_the_excel_file(self):
        with mock.patch.dict(os.environ, {"OUTREACH_STORAGE": ""}):
            from outreach.workbook import open_store
            self.assertIs(type(open_store()), MasterWorkbook)


if __name__ == "__main__":
    unittest.main()
