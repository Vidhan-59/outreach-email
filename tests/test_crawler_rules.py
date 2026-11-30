"""Email choice, domain rules, page parsing and product matching (no network)."""
import unittest
from unittest import mock

from bs4 import BeautifulSoup

from outreach.crawler import crawl, match, rules


class EmailRankTest(unittest.TestCase):
    def test_ranks(self):
        cases = {
            "purchasing@acme.com": 1, "info@acme.com": 3, "sales@acme.com": 4, "ecom@acme.com": 4,
            "care@acme.com": 4, "comercialmx@acme.com": 4, "regulatory@acme.com": 4, "india@acme.com": 4,
            "berje@berjeinc.com": 3, "carinsa@carinsa.com": 3, "akohut@infinity.com": 2, "ana@ventanas.com": 2,
        }
        for email, want in cases.items():
            with self.subTest(email=email):
                self.assertEqual(rules.email_rank(email), want)

    def test_named_contact_wins(self):
        self.assertEqual(rules.email_rank("jane.doe@acme.com", "Jane Doe"), 0)

    def test_never_used(self):
        for email in ("noreply@acme.com", "careers@acme.com", "bewerbung@acme.de", "privacy@acme.com", "jobs@acme.com"):
            with self.subTest(email=email):
                self.assertIsNone(rules.email_rank(email))


class DomainTest(unittest.TestCase):
    def test_company_domain(self):
        self.assertTrue(rules.on_company_domain("sales@excellentiaint.com", "excellentiainternational.com"))
        self.assertTrue(rules.on_company_domain("x@acme.co.uk", "acme.com"))
        self.assertTrue(rules.on_company_domain("x@uk.acme.com", "acme.com"))
        self.assertFalse(rules.on_company_domain("x@other.com", "acme.com"))
        self.assertFalse(rules.on_company_domain("x@ac.com", "acme.com"))

    def test_usable_emails_filters_and_sorts(self):
        site = {"root": "acme.com", "emails": {
            "info@acme.com": "https://acme.com/contact", "purchasing@acme.com": "https://acme.com/contact",
            "jobs@acme.com": "p", "someone@gmail.com": "p", "x@partner.com": "p"}}
        with mock.patch.object(rules, "has_mx", return_value=True):
            got = [e for _, e, _ in rules.usable_emails(site)]
        self.assertEqual(got, ["purchasing@acme.com", "info@acme.com"])

    def test_blocked_country_domain(self):
        site = {"root": "firma.de", "emails": {"info@firma.de": "p"}}
        with mock.patch.object(rules, "has_mx", return_value=True):
            self.assertEqual(rules.usable_emails(site), [])

    def test_redirect_to_another_company_is_not_their_site(self):
        # moringainitiative.com now redirects to nuqotrading.co.za: that firm's inbox is not the lead's
        site = {"root": "nuqotrading.co.za", "emails": {"info@nuqotrading.co.za": "https://nuqotrading.co.za/moringa/"}}
        with mock.patch.object(rules, "has_mx", return_value=True):
            self.assertEqual(rules.usable_emails(site, requested="http://www.moringainitiative.com"), [])
            same = {"root": "acme.com", "emails": {"info@acme.com": "p"}}
            self.assertEqual(len(rules.usable_emails(same, requested="https://www.acme.com/en")), 1)

    def test_mx_no_is_rechecked_later(self):
        rules._mx_cache.clear()
        with mock.patch.object(rules.subprocess, "run", side_effect=OSError) as run:
            self.assertFalse(rules.has_mx("flaky.example"))
            self.assertFalse(rules.has_mx("flaky.example"))
            self.assertEqual(run.call_count, 1)
            with mock.patch.object(rules.time, "monotonic", return_value=rules.time.monotonic() + 7200):
                rules.has_mx("flaky.example")
            self.assertEqual(run.call_count, 2)
        rules._mx_cache.clear()

    def test_employees(self):
        self.assertEqual(rules.employees("~450-550"), 500)
        self.assertEqual(rules.employees("1,200+"), 1200)
        self.assertIsNone(rules.employees("unknown"))


class PageParsingTest(unittest.TestCase):
    def test_email_extraction(self):
        key = 0x42
        cf = f"{key:02x}" + "".join(f"{ord(c) ^ key:02x}" for c in "jane@acme.com")
        page = (f'<a href="mailto:%20trading@kellys.com">x</a> <p>sales [at] acme [dot] com</p>'
                f'<a href="mailto:Info@Acme.com?subject=hi">y</a><span data-cfemail="{cf}">[email protected]</span>'
                f'<img src="logo@2x.png"> raw %20buyer@acme.com')
        got = crawl.emails_in(page, BeautifulSoup(page, "lxml"))
        self.assertEqual(sorted(got), ["buyer@acme.com", "info@acme.com", "jane@acme.com", "sales@acme.com", "trading@kellys.com"])

    def test_registrable(self):
        self.assertEqual(crawl.registrable("www.shop.acme.co.uk"), "acme.co.uk")
        self.assertEqual(crawl.registrable("www.acme.com"), "acme.com")


class ProductMatchTest(unittest.TestCase):
    def test_match_by_name_alias_and_cas(self):
        rows = {"Benzyl Acetate": {"CAS number": "140-11-4"}, "Amla Powder": {"Category": "Ayurvedic Products"},
                "Yara Yara Crystal": {}}
        index = match.product_index(list(rows), rows, {"nerolin yara yara": "Yara Yara Crystal"})
        text = "We stock benzyl-acetate, CAS 140-11-4, organic amla and Nerolin Yara Yara."
        self.assertEqual(set(match.match_products(text, index)), {"Benzyl Acetate", "Amla Powder", "Yara Yara Crystal"})
        self.assertEqual(match.match_products("Benzyl acetates are not listed; amlaxyz", index), [])


if __name__ == "__main__":
    unittest.main()
