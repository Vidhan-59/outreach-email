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

from outreach import cloud_search, storage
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
        self.search = cloud_search.CloudSearch()
        app = App(self.store, self.search, port=0)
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


class CloudSearchTest(CloudCase):
    def test_find_leads_now_leaves_a_request_for_the_pc(self):
        search = cloud_search.CloudSearch()
        self.assertTrue(search.run_now())
        self.assertFalse(search.run_now())                       # already requested
        status = search.status()
        self.assertTrue(status["running"])
        self.assertIn("office PC", status["progress"]["phase"])
        self.assertTrue(cloud_search.pending_request(cloud_search.read_status()))

    def test_old_request_is_dropped(self):
        old = (dt.datetime.now() - dt.timedelta(hours=3)).isoformat(timespec="seconds")
        cloud_search.write_status({"requested_by_dashboard": True, "requested": old})
        self.assertFalse(cloud_search.CloudSearch().status()["running"])

    def test_stale_run_is_reported(self):
        old = (dt.datetime.now() - dt.timedelta(minutes=45)).isoformat(timespec="seconds")
        cloud_search.write_status({"running": True, "heartbeat": old})
        status = cloud_search.CloudSearch().status()
        self.assertFalse(status["running"])
        self.assertIn("switched off", status["last_error"]["message"])

    def test_pc_picks_up_the_request_and_reports_progress(self):
        from outreach import scheduler
        cloud_search.CloudSearch().run_now()
        sched = scheduler.SearchScheduler(self.store)
        seen = []

        def fake_run(store, progress, **kw):
            sched._live._last = 0.0                              # skip the 5-second write throttle
            progress("Reading company websites (1/2)", 1, 2)
            seen.append(cloud_search.read_status())
            return {}

        with mock.patch.object(pipeline, "run", side_effect=fake_run):
            self.assertTrue(sched._requested_online())
            self.assertFalse(sched._requested_online())          # checked at most every 10 minutes
            sched.run_now(reason="requested from the online dashboard")
            for _ in range(100):
                if not sched._running:
                    break
                threading.Event().wait(0.05)
        self.assertEqual(seen[0]["phase"], "Reading company websites (1/2)")
        final = cloud_search.read_status()
        self.assertFalse(final["running"])
        self.assertFalse(cloud_search.pending_request(final))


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
