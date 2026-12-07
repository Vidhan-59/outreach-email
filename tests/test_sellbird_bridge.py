"""tools/sellbird_bridge: who is chosen as the contact, which email is used, and which searches run.
Offline: no site is fetched and no search is made. Skipped when the SellBird submodule isn't checked out."""
import importlib.util
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SELLBIRD_OK = (ROOT / "tools" / "sellbird" / "sellbird" / "__init__.py").exists() and sys.version_info >= (3, 11)


def load_bridge():
    spec = importlib.util.spec_from_file_location("sellbird_leads", ROOT / "tools" / "sellbird_bridge" / "sellbird_leads.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    mod.load_sellbird()
    return mod


def person(name, title, rank=50):
    first, last = name.split(" ", 1)
    return {"first_name": first, "last_name": last, "full_name": name, "title": title, "rank": rank,
            "source": "card", "evidence": f"{name} {title}", "evidence_url": "https://acme.example/team"}


@unittest.skipUnless(SELLBIRD_OK, "SellBird submodule not checked out (git submodule update --init tools/sellbird)")
class BridgeTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.b = load_bridge()

    def test_buyer_ranked_before_owner(self):
        # SellBird itself puts the owner first (rank 60 > 40); a raw-materials supplier wants purchasing.
        ranked = self.b.rank_people([person("John Carter", "Managing Director", 60),
                                     person("Maria Lopez", "Purchasing Manager", 40),
                                     person("Ana Ruiz", "R&D Director", 50)])
        self.assertEqual([p["full_name"] for p in ranked], ["Maria Lopez", "Ana Ruiz", "John Carter"])

    def test_own_published_address_wins(self):
        people = [person("John Carter", "Managing Director", 60), person("Maria Lopez", "Purchasing Manager", 40)]

        def usable(name):
            mine = {"Maria Lopez": "maria.lopez@acme.example", "John Carter": "j.carter@acme.example"}.get(name)
            out = [(3, "info@acme.example", "https://acme.example/contact")]
            out += [(0 if name else 2, e, "https://acme.example/team") for e in
                    ([mine] if mine else ["maria.lopez@acme.example", "j.carter@acme.example"])]
            return sorted(out)

        c = self.b.choose_contact(people, usable)
        self.assertEqual((c["person"]["full_name"], c["email"], c["status"]),
                         ("Maria Lopez", "maria.lopez@acme.example", "VERIFIED_ON_SITE"))
        self.assertEqual(self.b.contact_points(c), 15)

    def test_shared_inbox_when_nobody_has_an_address(self):
        people = [person("Maria Lopez", "Purchasing Manager")]
        usable = lambda name: [(1, "purchasing@acme.example", "p"), (2, "x.y@acme.example", "p"), (3, "info@acme.example", "p")]
        c = self.b.choose_contact(people, usable)
        self.assertEqual((c["email"], c["status"]), ("purchasing@acme.example", "GENERIC"))
        self.assertEqual(c["person"]["full_name"], "Maria Lopez")
        self.assertIn("x.y@acme.example", c["others"])          # an unnamed person's address is kept aside, not used

    def test_nothing_published(self):
        c = self.b.choose_contact([], lambda name: [])
        self.assertEqual((c["person"], c["email"], c["status"]), (None, "", ""))
        self.assertEqual(self.b.contact_points(c), 0)

    # contacts mode on a reviewed lead: review decisions stand

    def _site(self, own):
        """usable() for a site where `own` maps names to their published addresses, plus info@."""
        return lambda name: sorted([(3, "info@acme.example", "p")] +
                                   ([(0, own[name], "t")] if name in own else
                                    [(2, e, "t") for e in own.values()] if name is None else []))

    def test_rejected_name_is_not_brought_back(self):
        lead = {"contact_name": "", "designation": "", "business_email": "info@acme.example", "email_status": "GENERIC",
                "rejected_contacts": ["Private Label"], "score_breakdown": {"contact": 8}}
        self.assertEqual(self.b.improve_contact(lead, [person("Private Label", "Service Models")], self._site({})), [])
        self.assertEqual(lead["contact_name"], "")

    def test_salesperson_does_not_replace_reviewed_ceo(self):
        lead = {"contact_name": "Mark Becker", "designation": "CEO", "business_email": "info@acme.example",
                "email_status": "GENERIC", "score_breakdown": {"contact": 10}}
        people = [person("Mark Becker", "CEO"), person("Todd Strahm", "Senior Sales Director")]
        self.assertEqual(self.b.improve_contact(lead, people, self._site({"Todd Strahm": "todd@acme.example"})), [])
        self.assertEqual((lead["contact_name"], lead["business_email"]), ("Mark Becker", "info@acme.example"))

    def test_buyer_with_own_address_replaces_ceo(self):
        lead = {"contact_name": "Mark Becker", "designation": "CEO", "business_email": "info@acme.example",
                "email_status": "GENERIC", "score_breakdown": {"contact": 10}}
        people = [person("Mark Becker", "CEO"), person("Maria Lopez", "Purchasing Manager")]
        changed = self.b.improve_contact(lead, people, self._site({"Maria Lopez": "maria@acme.example"}))
        self.assertEqual(len(changed), 2)
        self.assertEqual((lead["contact_name"], lead["business_email"], lead["email_status"]),
                         ("Maria Lopez", "maria@acme.example", "VERIFIED_ON_SITE"))
        self.assertIn("info@acme.example", lead["other_emails"])
        self.assertEqual(lead["score_breakdown"]["contact"], 15)

    def test_missing_email_filled_with_shared_inbox(self):
        lead = {"contact_name": "", "designation": "", "business_email": "", "email_status": "", "score_breakdown": {}}
        self.assertEqual(self.b.improve_contact(lead, [], self._site({})), ["email -> info@acme.example"])
        self.assertEqual(lead["email_status"], "GENERIC")

    def test_evidence_names_the_page_each_product_is_on(self):
        # products are read across all pages; the first page must not stand for products found elsewhere
        page = lambda body: f"<html><body><p>{body}</p></body></html>"
        index = [("Turmeric Powder", ["turmeric"]), ("Moringa Powder", ["moringa"])]
        match = lambda text, idx: [name for name, words in idx if any(w in text.lower() for w in words)]
        import outreach.crawler.match as m
        real, m.match_products = m.match_products, match
        try:
            ev = self.b.evidence_from([("https://a.example/news", page("We stock turmeric.")),
                                       ("https://a.example/products", page("Moringa leaf powder"))], index, [])
        finally:
            m.match_products = real
        self.assertEqual(ev["product_pages"], {"Turmeric Powder": "https://a.example/news",
                                               "Moringa Powder": "https://a.example/products"})
        self.assertEqual(self.b.evidence_text(ev["products"], ev["product_pages"]),
                         "Own site lists Turmeric Powder (https://a.example/news); Moringa Powder (https://a.example/products).")

    def test_search_phrases_are_market_specific(self):
        cl = {"search_hints": ["fragrance manufacturer <country>", "IFRA member companies"],
              "buyer_types": ["Flavour manufacturer", "fragrance manufacturer"]}
        self.assertEqual(self.b.search_phrases(cl, "Spain", 8),
                         ["fragrance manufacturer Spain", "Flavour manufacturer Spain"])

    def test_only_free_providers(self):
        from sellbird.collectors.discover import PROVIDERS
        self.assertTrue(set(self.b.FREE_PROVIDERS) <= set(PROVIDERS))
        self.assertNotIn("dataforseo_serp", self.b.FREE_PROVIDERS)


if __name__ == "__main__":
    unittest.main()
