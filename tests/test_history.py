"""run-log.csv is shared by the app and /lead-run: neither may lose the other's rows or columns."""
import csv
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from outreach.crawler import pipeline


class HistoryTest(unittest.TestCase):
    def test_bom_and_extra_columns_survive(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "run-log.csv"
            log.write_text("﻿date,cluster,markets,file,leads,custom\n2026-11-01,C01,UK,a.xlsx,5,kept\n", encoding="utf-8")
            with mock.patch.object(pipeline, "RUN_LOG", log):
                pipeline._append_history({"date": "2026-11-30", "cluster": "", "leads": 0, "emails_found": 7})
                rows = pipeline.run_history()
            self.assertEqual([r["date"] for r in rows], ["2026-11-01", "2026-11-30"])
            self.assertEqual((rows[0]["custom"], rows[1]["emails_found"]), ("kept", "7"))

    def test_clean_candidate(self):
        c = pipeline._clean_candidate({"company": " Acme ", "employees_estimate": 250, "products_matched": ["A", "B"],
                                       "contact_name": None})
        self.assertEqual(c, {"company": "Acme", "employees_estimate": "250", "products_matched": "A, B", "contact_name": ""})


class LeadRunFinalizeLogTest(unittest.TestCase):
    def test_finalize_keeps_app_columns(self):
        """finalize.py rewrites run-log.csv; the app's emails_found column used to make it crash and wipe the file."""
        src = Path("tools/lead_run/finalize.py").read_text(encoding="utf-8")
        self.assertIn('extrasaction="ignore"', src)
        self.assertIn('encoding="utf-8-sig"', src)
        self.assertIn("os.replace(tmp, log)", src)


if __name__ == "__main__":
    unittest.main()
