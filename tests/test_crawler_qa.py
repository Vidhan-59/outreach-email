"""Crawler QA: one test per bug found in the crawler review (no network: a fake website answers every request)."""
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import requests
from bs4 import BeautifulSoup

from outreach.crawler import crawl, discover, emailfind, pipeline, rules
from outreach.integrations import hunter
from outreach.leads import Leads
from outreach.workbook import MasterWorkbook
from tests.test_leads_and_workbook import make_workbook

CFG = {"timeout_seconds": 5, "max_bytes": 2_000_000, "max_pages_per_site": 4, "max_seconds_per_site": 60,
       "delay_seconds": 0}


class FakeResponse:
    def __init__(self, url, status=200, ctype="text/html; charset=utf-8", body=""):
        self.url, self.status_code, self.text = url, status, body
        self.headers = {"Content-Type": ctype} if ctype is not None else {}
        self.encoding = "utf-8"
        self._body = body.encode("utf-8")

    def iter_content(self, size):
        yield self._body

    def close(self):
        pass


class FakeSite:
    """url -> FakeResponse, or an exception to raise. Anything else is a 404. Records every request."""

    def __init__(self, pages):
        self.pages, self.requests = pages, []
        self.headers = {}

    def get(self, url, **kw):
        self.requests.append(url)
        page = self.pages.get(url)
        if isinstance(page, Exception):
            raise page
        return page or FakeResponse(url, status=404)

    def close(self):
        pass


def crawl_with(pages, website, cfg=None, hints=()):
    c = crawl.Crawler({**CFG, **(cfg or {})})
    c.session = FakeSite(pages)
    with mock.patch.object(crawl.time, "sleep"):
        return c.crawl(website, hints), c.session.requests


def html_page(url, body, **kw):
    return FakeResponse(url, body=f"<html><body>{body}</body></html>", **kw)


class EmailExtractionTest(unittest.TestCase):
    def test_script_escaped_addresses_are_read_correctly(self):
        # ">info@acme.com" used to become "u003einfo@acme.com", ranked as a person above the real info@
        page = r'<script>var c="<p>info@acme.com</p>"; var d="\x3ebuyer@acme.com";</script>'
        self.assertEqual(crawl.emails_in(page, BeautifulSoup(page, "lxml")), {"info@acme.com", "buyer@acme.com"})


class LinkRankingTest(unittest.TestCase):
    def test_the_host_name_does_not_rank_links(self):
        self.assertNotIn("contact", crawl.link_label("https://contactlens.com/shop/lenses", "Lenses"))
        self.assertIn("contact", crawl.link_label("https://acme.com/en/contact-us", "Talk to us"))

    def test_page_key_ignores_scheme_www_and_trailing_slash(self):
        self.assertEqual(crawl.page_key("http://WWW.Acme.com/contact/"), crawl.page_key("https://acme.com/contact"))
        self.assertNotEqual(crawl.page_key("https://acme.com/a?p=1"), crawl.page_key("https://acme.com/a?p=2"))

    def test_contact_page_on_a_contact_named_domain_is_found_first(self):
        home = "https://contactlens.com"
        links = "".join(f'<a href="/shop/item{i}">Item {i}</a>' for i in range(10)) + '<a href="/about">About</a>'
        pages = {home: html_page(home, links),
                 "https://contactlens.com/about": html_page("https://contactlens.com/about", "sales@contactlens.com")}
        site, asked = crawl_with(pages, home, {"max_pages_per_site": 2})
        self.assertEqual(asked[1], "https://contactlens.com/about")
        self.assertIn("sales@contactlens.com", site["emails"])


class PolitenessTest(unittest.TestCase):
    def test_refusal_is_not_retried_over_http(self):
        site, asked = crawl_with({"https://shy.com": FakeResponse("https://shy.com", status=403)}, "https://shy.com")
        self.assertEqual(asked, ["https://shy.com"])
        self.assertIn("refused", site["error"])

    def test_http_site_is_not_fetched_twice(self):
        site, asked = crawl_with({}, "http://old.com")
        self.assertEqual(asked, ["http://old.com"])

    def test_failed_requests_count_toward_the_site_budget(self):
        home = "https://broken.com"
        links = "".join(f'<a href="/products/p{i}">Product {i}</a>' for i in range(40))
        site, asked = crawl_with({home: html_page(home, links)}, home, {"max_pages_per_site": 4})
        self.assertLessEqual(len(asked), 8)              # 2 x max_pages_per_site, 404s included

    def test_same_page_under_www_or_http_is_read_once(self):
        home = "https://acme.com"
        links = '<a href="https://www.acme.com/contact">C</a><a href="http://acme.com/contact/">C</a>'
        pages = {home: html_page(home, links),
                 "https://www.acme.com/contact": html_page("https://www.acme.com/contact", "info@acme.com")}
        site, asked = crawl_with(pages, home)
        self.assertEqual(asked.count("https://www.acme.com/contact") + asked.count("http://acme.com/contact/"), 1)

    def test_robots_rules_for_our_bot_name_are_honoured_when_switched_on(self):
        home = "https://private.com"
        robots = FakeResponse(home + "/robots.txt", ctype="text/plain",
                              body="User-agent: SheetalAromaticsLeadBot\nDisallow: /\n")
        site, _ = crawl_with({home: html_page(home, "x"), home + "/robots.txt": robots}, home, {"respect_robots": True})
        self.assertEqual(site["error"], "robots.txt disallows crawling")

    def test_page_without_content_type_is_read(self):
        home = "https://plain.com"
        site, _ = crawl_with({home: html_page(home, "info@plain.com", ctype=None)}, home)
        self.assertTrue(site["ok"])
        self.assertIn("info@plain.com", site["emails"])

    def test_pdf_is_not_downloaded(self):
        home = "https://docs.com"
        site, _ = crawl_with({home: FakeResponse(home, ctype="application/pdf", body="%PDF")}, home)
        self.assertFalse(site["ok"])


class RobustnessTest(unittest.TestCase):
    def test_a_bad_link_skips_only_that_page(self):
        home = "https://odd.com"
        pages = {home: html_page(home, '<a href="/contact">C</a> info@odd.com'), home + "/contact": ValueError("bad label")}
        site, _ = crawl_with(pages, home)
        self.assertTrue(site["ok"])
        self.assertIn("info@odd.com", site["emails"])

    def test_an_odd_website_never_stops_the_search(self):
        home = "https://odd.com"
        with mock.patch.object(crawl, "BeautifulSoup", side_effect=RecursionError("deeply nested page")):
            site, _ = crawl_with({home: html_page(home, "x")}, home)
        self.assertFalse(site["ok"])
        self.assertIn("crawler error", site["error"])

    def test_empty_website(self):
        site, asked = crawl_with({}, None)
        self.assertEqual((site["ok"], site["error"], asked), (False, "no website", []))

    def test_network_error_on_home_page(self):
        site, _ = crawl_with({"https://down.com": requests.ConnectionError(), "http://down.com": requests.ConnectionError()},
                             "down.com")
        self.assertEqual(site["error"], "ConnectionError")


class MailServerTest(unittest.TestCase):
    def test_null_mx_means_no_mail(self):
        null = "example.com\tMX preference = 0, mail exchanger = (root)\n"
        real = "acme.com\tMX preference = 10, mail exchanger = mx1.acme.com\n"
        self.assertFalse(rules.mail_exchangers_ok(null))
        self.assertTrue(rules.mail_exchangers_ok(real))
        self.assertTrue(rules.mail_exchangers_ok(null + real))
        self.assertFalse(rules.mail_exchangers_ok("*** can't find acme.invalid: Non-existent domain"))
        self.assertFalse(rules.mail_exchangers_ok("acme.com\tMX preference = 0, mail exchanger = .\n"))
        # Linux nslookup (GitHub Actions) puts the preference after the "="
        self.assertTrue(rules.mail_exchangers_ok("acme.com\tmail exchanger = 10 mx1.acme.com.\n"))
        self.assertFalse(rules.mail_exchangers_ok("example.com\tmail exchanger = 0 .\n"))


class ClaudeCliTest(unittest.TestCase):
    def test_missing_cli_is_an_error_not_a_crash(self):
        with mock.patch.object(discover, "claude_bin", side_effect=discover.ClaudeNotFound("not found")):
            self.assertEqual(emailfind._web_search([{"Company": "A", "Website": "a.com"}],
                                                   {"web_search_timeout_minutes": 1}), [])
            found, meta = discover.discover({"icp": "x"}, ["P"], "UK", [], 5, 1)
        self.assertEqual(found, [])
        self.assertIn("could not start", meta["error"])

    def test_unexpected_reply_shape(self):
        proc = mock.Mock(stdout="[1, 2]", stderr="", returncode=0)
        with mock.patch.object(discover, "claude_bin", return_value="claude"), \
                mock.patch.object(discover.subprocess, "run", return_value=proc):
            out, error = discover.run_claude("p", 1, "t-")
        self.assertIsNone(out)
        self.assertIn("unexpected", error)


class HunterReplyTest(unittest.TestCase):
    def test_unreadable_reply_is_a_hunter_error(self):
        bad = mock.Mock(status_code=200)
        bad.json.side_effect = ValueError("not json")
        with mock.patch.object(hunter.requests, "get", return_value=bad):
            with self.assertRaises(hunter.HunterError):
                hunter.Hunter("k").domain_search("acme.com")
            with self.assertRaises(hunter.HunterError):
                hunter.Hunter("k").searches_left()


class EmailFinderCountTest(unittest.TestCase):
    def test_email_added_by_hand_meanwhile_is_not_counted(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "master.xlsx"
            make_workbook(path)
            store = MasterWorkbook(path, Path(tmp) / "backups")
            rows = Leads(store).all()[1]                         # read before the user typed an email in Excel
            Leads(store)  # noqa: B018
            from openpyxl import load_workbook
            wb = load_workbook(path)
            ws = wb["Mailing List"]
            col = {c.value: c.column for c in ws[1]}
            row = next(r for r in range(2, ws.max_row + 1) if ws.cell(r, col["ID"]).value == "SA-004")
            ws.cell(row, col["Primary email"]).value = "typed@nomail.com"
            wb.save(path)

            class Site:
                def __init__(self, cfg):
                    pass

                def crawl(self, website, hints=()):
                    return {"ok": True, "root": "nomail.com", "pages": [], "text": "", "error": "",
                            "emails": {"info@nomail.com": "https://nomail.com/contact"}}

            cfg = {"crawl": {"parallel_sites": 1}, "email_finder": {"web_search": False, "hunter": {"enabled": False}}}
            with mock.patch.object(emailfind, "STATE_FILE", Path(tmp) / "ef.json"), \
                    mock.patch.object(emailfind.crawl, "Crawler", Site), \
                    mock.patch.object(emailfind.rules, "has_mx", return_value=True):
                summary = emailfind.find(store, rows, cfg, limit=20)
            self.assertEqual((summary["found"], summary["leads"]), (0, []))
            self.assertEqual(Leads(store).get("SA-004")["Primary email"], "typed@nomail.com")


class MarketsTest(unittest.TestCase):
    def test_no_market_left_is_a_clear_error(self):
        cfg = {"markets": [], "markets_per_run": 2}
        with mock.patch.object(pipeline, "run_history", return_value=[]):
            with self.assertRaises(pipeline.SearchError):
                pipeline.pick_markets(cfg, {"id": "C01"})


if __name__ == "__main__":
    unittest.main()
