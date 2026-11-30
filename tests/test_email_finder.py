"""Finding emails for companies already on file (no network: the crawler, web search and Hunter are stubbed)."""
import datetime as dt
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from openpyxl import load_workbook

from outreach.crawler import emailfind
from outreach.leads import Leads
from outreach.workbook import CONSENT_CHANNEL, EMAIL_ADDED, MasterWorkbook
from tests.test_leads_and_workbook import make_workbook

CFG = {"crawl": {"parallel_sites": 2}, "email_finder": {"web_search": False, "hunter": {"enabled": False}}}


def site(root, emails=None, ok=True):
    return {"ok": ok, "root": root, "pages": [], "emails": emails or {}, "text": "", "error": "" if ok else "HTTP 403"}


class FakeCrawler:
    sites = {}

    def __init__(self, cfg):
        pass

    def crawl(self, website, hints=()):
        return self.sites[website]


class EmailFinderTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        path = Path(self.tmp.name) / "master.xlsx"
        make_workbook(path)
        self.store = MasterWorkbook(path, Path(self.tmp.name) / "backups")
        self.patches = [mock.patch.object(emailfind, "STATE_FILE", Path(self.tmp.name) / "email-finder.json"),
                        mock.patch.object(emailfind.crawl, "Crawler", FakeCrawler),
                        mock.patch.object(emailfind.rules, "has_mx", return_value=True)]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    def rows(self):
        return Leads(self.store).all()[1]

    def test_only_companies_without_email_that_may_be_emailed(self):
        ids = [r["ID"] for r in self.rows() if emailfind.needs_email(r)]
        self.assertEqual(ids, ["SA-004"])

    def test_found_email_is_written_and_counts_as_new_today(self):
        FakeCrawler.sites = {"https://nomail.com": site("nomail.com", {"purchasing@nomail.com": "https://nomail.com/contact",
                                                                       "jobs@nomail.com": "https://nomail.com/careers"})}
        summary = emailfind.find(self.store, self.rows(), CFG, limit=20)
        self.assertEqual((summary["tried"], summary["found"]), (1, 1))
        lead = Leads(self.store).get("SA-004")
        self.assertEqual(lead["Primary email"], "purchasing@nomail.com")
        self.assertEqual(lead[EMAIL_ADDED], dt.date.today().isoformat())
        self.assertEqual(lead["Next action"], "Ready to email")
        self.assertIn("via website", lead["Notes"])
        self.assertFalse(any(emailfind.needs_email(r) for r in self.rows()))

    def test_not_found_is_retried_after_a_week_then_given_up(self):
        FakeCrawler.sites = {"https://nomail.com": site("nomail.com")}
        emailfind.find(self.store, self.rows(), CFG, limit=20)
        conf = emailfind.settings(CFG)
        state = emailfind.load_state()
        self.assertEqual(state["leads"]["SA-004"]["tries"], 1)
        today = dt.date.today()
        self.assertEqual(emailfind.queue(self.rows(), conf, state, today), [])
        self.assertEqual(len(emailfind.queue(self.rows(), conf, state, today + dt.timedelta(days=7))), 1)
        state["leads"]["SA-004"]["tries"] = conf["max_tries"]
        self.assertEqual(emailfind.queue(self.rows(), conf, state, today + dt.timedelta(days=30)), [])

    def test_found_while_excel_is_open_is_kept_for_next_run(self):
        FakeCrawler.sites = {"https://nomail.com": site("nomail.com", {"info@nomail.com": "https://nomail.com/contact"})}
        real_edit = self.store.edit
        with mock.patch.object(self.store, "edit", side_effect=emailfind.WorkbookLocked("open")):
            first = emailfind.find(self.store, self.rows(), CFG, limit=20)
        self.assertEqual(first["found"], 0)
        self.assertEqual(len(emailfind.load_state()["pending"]), 1)
        self.store.edit = real_edit
        second = emailfind.find(self.store, self.rows(), CFG, limit=20)
        self.assertEqual((second["found"], second["leads"][0]["email"]), (1, "info@nomail.com"))
        self.assertEqual(Leads(self.store).get("SA-004")["Primary email"], "info@nomail.com")
        self.assertEqual(emailfind.load_state()["pending"], [])

    def test_hunter_pick_keeps_published_company_inboxes_only(self):
        found = [{"email": "jane@gmail.com", "confidence": 99, "sources": ["x"], "verification": "valid"},
                 {"email": "hr@nomail.com", "confidence": 99, "sources": ["x"], "verification": "valid"},
                 {"email": "guess@nomail.com", "confidence": 95, "sources": [], "verification": None},
                 {"email": "low@nomail.com", "confidence": 40, "sources": ["x"], "verification": None},
                 {"email": "info@nomail.com", "confidence": 90, "sources": ["https://dir.example/nomail"], "verification": None},
                 {"email": "buying@nomail.com", "confidence": 80, "sources": ["https://nomail.com/c"], "verification": None}]
        rank, email, page, others = emailfind._hunter_pick(found, "nomail.com", 70)
        self.assertEqual((email, page, others), ("buying@nomail.com", "https://nomail.com/c", ["info@nomail.com"]))


class FollowUpFormulaTest(unittest.TestCase):
    def test_upgrade_excludes_consent_leads_from_follow_ups(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "master.xlsx"
            make_workbook(path)
            wb = load_workbook(path)
            ws = wb["Mailing List"]
            col = {c.value: c.column for c in ws[1]}
            ws.cell(2, col["Next follow-up"]).value = '=IF(AND(LEFT(N2,4)="Sent",Q2<>"",S2<>"Yes",O2<3),Q2+4,"")'
            wb.save(path)
            store = MasterWorkbook(path, Path(tmp) / "backups")
            self.assertTrue(store.needs_upgrade())
            store.upgrade()
            self.assertFalse(store.needs_upgrade())
            formula = load_workbook(path)["Mailing List"].cell(2, col["Next follow-up"]).value
            self.assertIn(CONSENT_CHANNEL, formula)


if __name__ == "__main__":
    unittest.main()
