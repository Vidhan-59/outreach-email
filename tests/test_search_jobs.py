"""The on-demand search ("Find leads" button), run step by step like the dashboard runs it. No network: directory
pages, company websites, DNS and the sanctions lists are stubbed; records live in an in-memory store."""
import datetime as dt
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from outreach import search_jobs, storage
from outreach.crawler import crawl, match, pipeline, seeds
from outreach.leads import LeadError, Leads
from outreach.workbook import CloudWorkbook, domain_of
from tests.test_leads_and_workbook import make_workbook

DIRECTORY = "https://fragrance-assoc.example/members"
DIRECTORY_HTML = """<html><body><h1>Members</h1>
<a href="/about">About us</a>
<a href="https://www.fragrance-house.co.uk/">Fragrance House Ltd</a>
<a href="https://newbuyer.com">Website</a>
<a href="https://acme.com">Acme</a>
<a href="https://facebook.com/assoc">Facebook</a>
<a href="https://www.gov.uk/rules">Rules</a>
<a href="https://fragrance-house.co.uk/contact">Fragrance House (again)</a>
</body></html>"""


def site(root, emails=(), text="", ok=True, name=""):
    return {"ok": ok, "root": root, "pages": [f"https://{root}/"], "text": text, "error": "" if ok else "HTTP 403",
            "emails": {e: f"https://{root}/contact" for e in emails}, "site_name": name}


SITES = {
    "https://nomail.com": site("nomail.com", ["info@nomail.com"]),
    "https://www.fragrance-house.co.uk": site("fragrance-house.co.uk", ["purchasing@fragrance-house.co.uk"],
                                              "Fragrance manufacturer. We buy benzyl acetate for perfume compounds."),
    "https://newbuyer.com": site("newbuyer.com", [], "Perfume and fragrance house", name="New Buyer Inc"),
    "https://claudeco.com": site("claudeco.com", ["sales@claudeco.com"],
                                 "Flavor and fragrance manufacturer using benzyl acetate. United States"),
}


class FakeCrawler:
    def __init__(self, cfg):
        pass

    def crawl(self, website, hints=()):
        return SITES.get(website.rstrip("/"), site(domain_of(website), ok=False))


def context(cluster_id, cfg):
    names = ["Benzyl Acetate"]
    prod_rows = {"Benzyl Acetate": {"Priority": "1", "Email link (tracked)": "https://sheetal.example/benzyl"}}
    return {"cl": {"id": "C01", "name": "Aromatic chemicals for fragrance & flavour",
                   "buyer_types": ["Fragrance manufacturer"]},
            "names": names, "aliases": {}, "prod_rows": prod_rows, "index": match.product_index(names, prod_rows, {}),
            "keywords": ["fragrance", "perfume", "flavor"], "eu_excluded": set()}


class SearchJobsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        local = Path(self.tmp.name) / "local.xlsx"
        make_workbook(local)
        self.blobs = storage.MemoryBlobStore()
        self.blobs.put(storage.WORKBOOK_BLOB, local.read_bytes(), expect=0)
        self.store = CloudWorkbook(self.blobs, cache=Path(self.tmp.name) / "copy" / "m.xlsx")

        def known(*_a, **_k):
            return [(r["Company"], domain_of(r.get("Website")), domain_of(r.get("Primary email")), r.get("Country"), "test")
                    for r in Leads(self.store).all()[1]]

        self.patches = [
            mock.patch.dict(os.environ, {"OUTREACH_STORAGE": "postgres"}),
            mock.patch.object(storage, "_store", self.blobs),
            mock.patch.object(crawl, "Crawler", FakeCrawler),
            mock.patch.object(crawl, "fetch_page", lambda url, cfg, seconds=25: (DIRECTORY_HTML, url) if url == DIRECTORY else (None, url)),
            mock.patch.object(seeds, "load", lambda: {"C01": [{"url": DIRECTORY, "country": "United Kingdom"}]}),
            mock.patch.object(search_jobs, "_cluster_context", context),
            mock.patch.object(search_jobs, "_sanction_entities", lambda: ([], "2026-11-30")),
            mock.patch.object(search_jobs, "known_companies", known),
            mock.patch.object(pipeline.rules, "has_mx", return_value=True),
            mock.patch.object(search_jobs.hunter_api, "api_key", return_value=None),
        ]
        for p in self.patches:
            p.start()
        self.jobs = search_jobs.SearchJobs(self.store)

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()
        self.tmp.cleanup()

    def run_to_end(self, job):
        for _ in range(40):
            job = self.jobs.step(job["id"])
            if job["status"] != "running":
                return job
        self.fail("the search didn't finish")

    def test_crawler_search_end_to_end(self):
        job = self.run_to_end(self.jobs.start("crawler", "C01"))
        self.assertEqual(job["status"], "done", job.get("error"))
        s = job["summary"]
        self.assertEqual((s["emails_found"], s["added"]), (1, 1))
        rows = {r["Company"]: r for r in Leads(self.store).all()[1]}
        self.assertEqual(rows["Nomail Ltd"]["Primary email"], "info@nomail.com")
        new = rows["Fragrance House Ltd"]
        self.assertEqual((new["Primary email"], new["Country"]), ("purchasing@fragrance-house.co.uk", "United Kingdom"))
        self.assertIn("Found in directory", new["Notes"])
        self.assertTrue(any("same website" in k for k in s["rejected"]), s["rejected"])     # acme.com is on file
        self.assertTrue(any("no usable email" in k for k in s["rejected"]), s["rejected"])  # newbuyer.com
        state = pipeline.load_state()
        self.assertEqual(state["last_result"]["added"], 1)
        self.assertIn(DIRECTORY, state["seed_last_used"])
        self.assertEqual(pipeline.run_history()[-1]["emails_found"], "1")

    def test_claude_answer_is_checked_by_the_crawler(self):
        answer = 'Here you go:\n```json\n[{"company": "Claude Co", "website": "https://claudeco.com", ' \
                 '"country": "United States", "buyer_type": "Fragrance manufacturer"},' \
                 '{"company": "Acme", "website": "https://acme.com"}]\n```'
        job = self.run_to_end(self.jobs.start("claude", "C01", "United States", answer, find_emails=False))
        self.assertEqual((job["status"], job["summary"]["added"]), ("done", 1))
        new = Leads(self.store).get("SA-005")
        self.assertEqual(new["Primary email"], "sales@claudeco.com")
        self.assertIn("Found by Claude", new["Notes"])

    def test_unreadable_answer(self):
        with self.assertRaises(LeadError):
            self.jobs.start("claude", "C01", "United States", "Sorry, I couldn't search.")

    def test_one_search_at_a_time_and_one_page_per_step(self):
        job = self.jobs.start("crawler", "C01")
        with self.assertRaises(LeadError):
            self.jobs.start("crawler", "C01")
        record = self.jobs._load()
        record["lease_until"] = time.time() + 60                  # another page is running a step
        self.jobs._save(record)
        with self.assertRaises(search_jobs.Busy):
            self.jobs.step(job["id"])
        self.assertEqual(self.jobs.stop()["status"], "stopped")
        self.jobs.start("crawler", "C01")                         # a new one may start after a stop

    def test_closed_page_shows_as_paused(self):
        self.jobs.start("crawler", "C01")
        record = self.jobs._load()
        record["updated"] = (dt.datetime.now() - dt.timedelta(minutes=10)).isoformat(timespec="seconds")
        self.jobs._save(record)
        status = self.jobs.status()
        self.assertTrue(status["running"])
        self.assertTrue(status["job"]["paused"])

    def test_failed_step_is_reported(self):
        job = self.jobs.start("crawler", "C01", find_emails=False)
        with mock.patch.object(crawl, "fetch_page", side_effect=RuntimeError("boom")):
            job = self.jobs.step(job["id"])
        self.assertEqual(job["status"], "failed")
        self.assertIn("boom", self.jobs.status()["last_error"]["message"])


class SeedLinksTest(unittest.TestCase):
    def test_company_links(self):
        links = seeds.company_links(DIRECTORY_HTML, DIRECTORY)
        self.assertEqual([l["website"] for l in links],
                         ["https://www.fragrance-house.co.uk", "https://newbuyer.com", "https://acme.com"])
        self.assertEqual([l["company"] for l in links], ["Fragrance House Ltd", "Newbuyer", "Acme"])
        self.assertTrue(links[1]["name_from_domain"])

    def test_country_from_domain_or_address(self):
        self.assertEqual(search_jobs.infer_country({"text": ""}, "https://acme.co.uk"), "United Kingdom")
        text = "Acme Inc, 12 Main St, Newark, NJ, United States. Shipping across the United States."
        self.assertEqual(search_jobs.infer_country({"text": text}, "https://acme.com"), "United States")
        self.assertEqual(search_jobs.infer_country({"text": "We export worldwide."}, "https://acme.com"), "")


if __name__ == "__main__":
    unittest.main()
