"""Lead tracking rules and workbook writes, on a small throwaway workbook."""
import datetime as dt
import tempfile
import unittest
from pathlib import Path

from openpyxl import Workbook, load_workbook

from outreach.leads import LeadError, Leads, as_date, next_follow_up
from outreach.workbook import ADDED_ON, LEAD_SOURCE, MasterWorkbook, append_leads

COLUMNS = ["ID", "Segment", "Company", "Website", "Country", "Region", "Fit (1-5)", "Primary email", "Email type",
           "OK to cold email", "Channel", "Next action", "Recommended products", "Send status", "Sequence step",
           "First sent", "Last sent", "Next follow-up", "Replied?", "Reply date", "Outcome", "Owner", "Notes"]


def make_workbook(path: Path) -> None:
    wb = Workbook()
    ws = wb.active
    ws.title = "Mailing List"
    ws.append(COLUMNS)
    leads = [
        {"ID": "SA-001", "Company": "Acme", "Website": "https://acme.com", "Country": "United States",
         "Primary email": "info@acme.com", "OK to cold email": "Yes", "Channel": "Email"},
        {"ID": "SA-002", "Company": "Mzansi", "Website": "https://mzansi.co.za", "Country": "South Africa",
         "Primary email": "info@mzansi.co.za", "OK to cold email": "Check", "Channel": "Email (consent request)"},
        {"ID": "SA-003", "Company": "Berlin GmbH", "Website": "https://berlin.de", "Country": "Germany",
         "Primary email": "info@berlin.de", "OK to cold email": "No", "Channel": "LinkedIn / phone"},
        {"ID": "SA-004", "Company": "Nomail Ltd", "Website": "https://nomail.com", "Country": "United States",
         "OK to cold email": "Yes", "Channel": "Email"},
    ]
    for lead in leads:
        ws.append([{"Send status": "Not sent", "Sequence step": 0, "Replied?": "No", **lead}.get(c) for c in COLUMNS])
    wb.create_sheet("Products").append(["Product name"])
    wb.save(path)


class LeadRulesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        path = Path(self.tmp.name) / "master.xlsx"
        make_workbook(path)
        self.store = MasterWorkbook(path, Path(self.tmp.name) / "backups")
        self.leads = Leads(self.store)

    def tearDown(self):
        self.tmp.cleanup()

    def backdate(self, lead_id, days=4):
        self.leads.update(lead_id, {"Last sent": (dt.date.today() - dt.timedelta(days=days)).isoformat()})

    def test_sequence_and_follow_up(self):
        lead = self.leads.act("SA-001", "sent", {"owner": "Vidhan"})
        self.assertEqual((lead["Send status"], lead["Sequence step"], lead["Owner"]), ("Sent - step 1", 1, "Vidhan"))
        self.assertEqual(lead["Next follow-up"], (dt.date.today() + dt.timedelta(days=4)).isoformat())
        self.backdate("SA-001")
        self.leads.act("SA-001", "sent")
        self.backdate("SA-001")
        lead = self.leads.act("SA-001", "sent")
        self.assertEqual((lead["Send status"], lead["Sequence step"], lead["Next follow-up"]), ("Sent - follow-up 2", 3, None))
        self.backdate("SA-001")
        with self.assertRaises(LeadError):                      # never a 4th email
            self.leads.act("SA-001", "sent")
        self.assertTrue(list((Path(self.tmp.name) / "backups").glob("*.xlsx")), "a backup is made before saving")

    def test_double_click_counts_one_email(self):
        self.leads.act("SA-001", "sent")
        with self.assertRaises(LeadError):
            self.leads.act("SA-001", "sent")
        self.assertEqual(self.leads.get("SA-001")["Sequence step"], 1)

    def test_excel_serial_and_us_dates(self):
        self.assertEqual(as_date(46356), dt.date(2026, 11, 30))
        self.assertEqual(as_date("11/30/2026"), dt.date(2026, 11, 30))

    def test_reply_stops_follow_ups_and_blocks_not_interested(self):
        self.leads.act("SA-001", "sent")
        lead = self.leads.act("SA-001", "replied-not-interested")
        self.assertIsNone(lead["Next follow-up"])
        with self.assertRaises(LeadError):
            self.leads.act("SA-001", "sent")

    def test_country_block_and_missing_email(self):
        with self.assertRaises(LeadError):
            self.leads.act("SA-003", "sent")
        with self.assertRaises(LeadError):
            self.leads.act("SA-004", "sent")

    def test_consent_lead_gets_one_email(self):
        lead = self.leads.act("SA-002", "sent")
        self.assertIsNone(lead["Next follow-up"])
        with self.assertRaises(LeadError):
            self.leads.act("SA-002", "sent")
        self.leads.act("SA-002", "replied-interested")
        self.assertEqual(self.leads.act("SA-002", "sent")["Sequence step"], 2)

    def test_research_columns_are_read_only(self):
        with self.assertRaises(LeadError):
            self.leads.update("SA-001", {"Company": "Renamed"})

    def test_activity_is_logged(self):
        self.leads.act("SA-001", "sent")
        self.leads.act("SA-001", "replied-interested")
        page = self.leads.activity(page=1, size=1)
        self.assertEqual((page["total"], page["activity"][0]["action"]), (2, "Replied - interested"))
        self.assertEqual(self.leads.activity(page=2, size=1)["activity"][0]["action"], "Email sent (step 1)")

    def test_dates_typed_as_text(self):
        self.assertEqual(as_date("25-Nov-2026"), dt.date(2026, 11, 25))
        self.assertEqual(as_date("25/11/2026"), dt.date(2026, 11, 25))
        self.assertIsNone(as_date("soon"))
        lead = {"Send status": "Sent - step 1", "Last sent": "25-Nov-2026", "Sequence step": "1", "Replied?": "No"}
        self.assertEqual(next_follow_up(lead), "2026-11-29")


class ProductsTabTest(unittest.TestCase):
    """Compose writes product blocks only from what the Products tab records."""

    def test_products_keyed_by_name_with_filled_email_fields_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "master.xlsx"
            make_workbook(path)
            wb = load_workbook(path)
            del wb["Products"]
            ws = wb.create_sheet("Products")
            ws.append(["Priority", "Category", "Product name", "CAS number", "Typical grade", "Physical form",
                       "Short description", "Applications", "Email link (tracked)"])
            ws.append(["1", "Aromatic Chemicals", "Benzyl Acetate", "140-11-4", "99%+", "Liquid", "Ester.",
                       "Perfumery, Flavours", "https://example.com/benzyl-acetate"])
            ws.append(["2", "Specialty Chemicals", " Test Salt ", None, "", "Powder", None, None, None])
            ws.append([None] * 9)
            wb.save(path)
            products = Leads(MasterWorkbook(path, Path(tmp) / "backups")).products()
        self.assertEqual(products, {
            "Benzyl Acetate": {"CAS number": "140-11-4", "Typical grade": "99%+", "Physical form": "Liquid",
                               "Applications": "Perfumery, Flavours",
                               "Email link (tracked)": "https://example.com/benzyl-acetate"},
            "Test Salt": {"Physical form": "Powder"},
        })

    def test_no_products_tab_means_no_products(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "master.xlsx"
            make_workbook(path)
            wb = load_workbook(path)
            del wb["Products"]
            wb.save(path)
            leads = Leads(MasterWorkbook(path, Path(tmp) / "backups"))
            self.assertEqual(leads.products(), {})
            self.assertEqual(len(leads.all()[1]), 4)


class AppendLeadsTest(unittest.TestCase):
    def test_append_assigns_ids_skips_known_sites_and_adds_columns(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "master.xlsx"
            make_workbook(path)
            store = MasterWorkbook(path, Path(tmp) / "backups")
            rows = [{"Company": "New Co", "Website": "https://www.newco.com", "Country": "United Kingdom",
                     "Primary email": "buying@newco.com", "Recommended products": "Benzyl Acetate",
                     "Send status": "Not sent", "Sequence step": 0, "Replied?": "No"},
                    {"Company": "Acme again", "Website": "http://acme.com/en", "Primary email": "x@acme.com"}]
            added = store.edit(lambda wb: append_leads(wb, rows))
            self.assertEqual([lead_id for lead_id, _ in added], ["SA-005"])
            ws = load_workbook(path)["Mailing List"]
            head = [c.value for c in ws[1]]
            self.assertIn(ADDED_ON, head)
            self.assertIn(LEAD_SOURCE, head)
            last = {h: ws.cell(ws.max_row, i + 1).value for i, h in enumerate(head)}
            self.assertEqual(last["ID"], "SA-005")
            self.assertEqual(last[LEAD_SOURCE], "Daily crawler")
            self.assertTrue(str(last["Next follow-up"]).startswith("=IF("))
            lead = Leads(store).get("SA-005")
            self.assertEqual(lead[ADDED_ON], dt.date.today().isoformat())

    def test_append_never_overwrites_hand_typed_rows_and_dedupes_batch(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "master.xlsx"
            make_workbook(path)
            wb = load_workbook(path)
            ws = wb["Mailing List"]
            ws.cell(ws.max_row + 1, COLUMNS.index("Company") + 1, "Hand Added Ltd")   # no ID
            wb.save(path)
            store = MasterWorkbook(path, Path(tmp) / "backups")
            row = {"Company": "New Co", "Website": "https://newco.com", "Primary email": "buying@newco.com"}
            added = store.edit(lambda wb: append_leads(wb, [row, dict(row, Company="New Co again")]))
            self.assertEqual(len(added), 1)
            companies = {lead["Company"]: lead["ID"] for lead in Leads(store).all()[1]}
            self.assertIn("Hand Added Ltd", companies)
            self.assertTrue(companies["Hand Added Ltd"].startswith("SA-"), "the hand-typed row got an ID")
            self.assertNotEqual(companies["Hand Added Ltd"], companies["New Co"])


if __name__ == "__main__":
    unittest.main()
