import json
import tempfile
import unittest
from datetime import date
from pathlib import Path

from autopilot.caps import load_caps
from autopilot.chrome_queue import build, main as cq_main, record
from autopilot.ledger import Tracker
from autopilot.paths import Settings

HEADER = "date,company,sector,role,role_type,channel,status,contact_person,fit_rating,notes,cv_file,cover_letter_file,source,deadline\n"


class ChromeQueueTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.s = Settings.for_root(self.root)
        rows = [
            ("Amat", "EE Intern", "drafted", "80", "autopilot 2026-11-15 needs account (workday)", "amat_ee"),
            ("Moto", "PCB Intern", "drafted", "82", "autopilot 2026-11-15 parked - account form stalled", "moto_pcb"),
            ("Zip", "FW Intern", "drafted", "75", "autopilot 2026-11-15 VERIFY MANUALLY - captcha", "zip_fw"),
            ("Bad", "X Intern", "drafted", "70", "autopilot 2026-11-15 verification failed: page 2", "bad_x"),
            ("Done", "Y Intern", "applied", "90", "autopilot 2026-11-15 submitted", "done_y"),
            ("Nopdf", "Z Intern", "drafted", "70", "autopilot 2026-11-15 needs account (icims)", "nopdf_z"),
        ]
        lines = [HEADER]
        for c, role, st, fit, note, slug in rows:
            lines.append(f"2026-11-15,{c},,{role},internship,online,{st},,{fit},{note},cv/main_{slug}.tex,,https://x/{slug},\n")
            folder = self.s.submit / slug
            folder.mkdir(parents=True)
            if slug != "nopdf_z":
                (folder / f"main_{slug}.pdf").write_bytes(b"%PDF")
        self.s.tracker.write_text("".join(lines))

    def _add(self, company, note, fit="85"):
        slug = company.lower()
        with self.s.tracker.open("a") as f:
            f.write(f"2026-11-15,{company},,Q Intern,internship,online,drafted,,{fit},\"{note}\",cv/main_{slug}.tex,,https://x/{slug},\n")
        (self.s.submit / slug).mkdir(parents=True)
        (self.s.submit / slug / f"main_{slug}.pdf").write_bytes(b"%PDF")

    def test_answered_question_requeues_a_needs_you_job_but_not_a_skipped_one(self):
        self._add("Asked", "autopilot 2026-11-15 needs account (workday); chrome 2026-11-16 needs_you: question queued (Q7)")
        self._add("Answered", "autopilot 2026-11-15 needs account (workday); chrome 2026-11-16 needs_you: question queued (Q8); "
                              "requeued from review page 2026-11-29 (answers)")
        self._add("Skipped", "autopilot 2026-11-15 needs account (workday); chrome 2026-11-16 needs_you: transcript; user: skip; "
                             "requeued from review page 2026-11-29 (answers)")
        self._add("AgainStuck", "autopilot 2026-11-15 needs account (workday); chrome 2026-11-16 needs_you: Q1; "
                                "requeued from review page 2026-11-29 (answers); chrome 2026-11-30 needs_you: security code")
        names = [j["company"] for j in build(self.s, date(2026, 11, 30))]
        self.assertIn("Answered", names)
        for blocked in ("Asked", "Skipped", "AgainStuck"):
            self.assertNotIn(blocked, names)

    def test_queues_only_unclicked_drafts_with_pdfs_best_fit_first(self):
        q = build(self.s, date(2026, 11, 15))
        self.assertEqual([j["company"] for j in q], ["Moto", "Amat"])

    def test_record_moves_only_queued_jobs(self):
        day = self.s.runs / "2026-11-15"
        day.mkdir(parents=True)
        (day / "chrome-queue.json").write_text(json.dumps(build(self.s, date(2026, 11, 15))))
        res = day / "chrome-results.json"
        res.write_text(json.dumps([
            {"company": "Amat", "role": "EE Intern", "status": "applied", "note": "confirmation page"},
            {"company": "Moto", "role": "PCB Intern", "status": "needs_you", "note": "captcha"},
            {"company": "Zip", "role": "FW Intern", "status": "applied", "note": "not queued"},
        ]))
        counts = record(self.s, res, date(2026, 11, 15))
        self.assertEqual(counts, {"applied": 1, "needs_you": 1, "ignored": 1})
        st = {r["company"]: r["status"] for r in Tracker(self.s.tracker).rows()}
        self.assertEqual((st["Amat"], st["Moto"], st["Zip"]), ("applied", "drafted", "drafted"))

    def test_company_cap_drops_jobs_past_the_limit_counting_already_queued(self):
        for slug, co, fit in (("moto_two", "Moto", "70"), ("moto_three", "Moto", "60")):
            (self.s.submit / slug).mkdir(parents=True)
            (self.s.submit / slug / f"main_{slug}.pdf").write_bytes(b"%PDF")
            with open(self.s.tracker, "a") as f:
                f.write(f"2026-11-15,{co},,{slug},internship,online,drafted,,{fit},autopilot 2026-11-15 needs account (x),"
                        f"cv/main_{slug}.tex,,https://x/{slug},\n")
        q = build(self.s, date(2026, 11, 15), caps={})
        self.assertEqual([j["company"] for j in q].count("Moto"), 3)        # no entry, no limit
        q = build(self.s, date(2026, 11, 15), caps={"moto": (2, 30)})
        self.assertEqual([(j["company"], j["fit"]) for j in q if j["company"] == "Moto"], [("Moto", "82"), ("Moto", "70")])
        self.assertIn("Amat", [j["company"] for j in q])
        # one submission already in the tracker leaves room for one queued job
        with open(self.s.tracker, "a") as f:
            f.write("2026-11-10,Moto,,Old,internship,online,applied,,,,,,,\n")
        q = build(self.s, date(2026, 11, 15), caps={"moto": (2, 30)})
        self.assertEqual([j["fit"] for j in q if j["company"] == "Moto"], ["82"])

    def test_build_reads_caps_file_and_survives_a_broken_one(self):
        self.s.autopilot.mkdir(exist_ok=True)
        self.s.caps_file.write_text(json.dumps({"Moto": {"max": 1, "window_days": None, "source": "x"}}))
        self.assertEqual([j["company"] for j in build(self.s, date(2026, 11, 15))], ["Moto", "Amat"])
        self.s.tracker.write_text(self.s.tracker.read_text() + "2026-11-10,Moto,,Old,internship,online,applied,,,,,,,\n")
        self.assertEqual([j["company"] for j in build(self.s, date(2026, 11, 15))], ["Amat"])
        self.s.caps_file.write_text("{broken")
        self.assertEqual([j["company"] for j in build(self.s, date(2026, 11, 15))], ["Moto", "Amat"])

    def test_cap_subcommand_records_with_stricter_merge(self):
        from unittest import mock
        self.s.autopilot.mkdir(exist_ok=True)
        with mock.patch("autopilot.chrome_queue.Settings.default", return_value=self.s):
            self.assertEqual(cq_main(["cap", "--company", "Wing", "--max", "4", "--window-days", "30",
                                      "--quote", "up to 4 applications in 30 days"]), 0)
            self.assertEqual(cq_main(["cap", "--company", "Wing", "--max", "6", "--quote", "x"]), 0)
            self.assertEqual(load_caps(self.s.caps_file)["wing"], (4, None))
            self.assertEqual(cq_main(["cap", "--company", "Wing"]), 2)             # --max is required
            self.s.caps_file.write_text("{broken")
            self.assertEqual(cq_main(["cap", "--company", "Wing", "--max", "2", "--quote", "x"]), 1)


if __name__ == "__main__":
    unittest.main()


class ChromeQueueLivenessTests(ChromeQueueTests):
    def test_closed_postings_leave_the_queue_as_a_note_not_a_status(self):
        closed = lambda url: "closed" if "moto_pcb" in url else "unknown"   # noqa: E731
        q = build(self.s, date(2026, 11, 15), liveness=closed)
        self.assertEqual([j["company"] for j in q], ["Amat"])
        row = next(r for r in Tracker(self.s.tracker).rows() if r["company"] == "Moto")
        self.assertEqual(row["status"], "drafted")
        self.assertIn("posting closed", row["notes"])
        self.assertEqual([j["company"] for j in build(self.s, date(2026, 11, 15))], ["Amat"])
