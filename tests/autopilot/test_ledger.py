import tempfile
import unittest
from pathlib import Path

from autopilot.ledger import Accounts, Seen, Tracker, archive_slug, norm_company, norm_url, sanitize_note
from tests.autopilot.helpers import TRACKER_HEADER

ROW_ATOMS = ("2026-10-10,Atoms,Robotics,Electrical Engineering Intern,internship,online,applied,,86,"
             "\"SF onsite; $50/hr\",cv/a.tex,cover_letters/a.tex,"
             "https://job-boards.greenhouse.io/atoms/jobs/8869094002,\n")
ROW_MILL = ("2026-10-10,Mill,Consumer,\"Electrical Engineering Intern, Summer 2027\",internship,online,drafted,,81,"
            "note,cv/m.tex,,https://job-boards.greenhouse.io/mill/jobs/4737766005,\n")
ROW_OLD = "2025-01-01,Helion,Fusion,EE Intern,internship,online,rejected,,50,,,,,\n"


class Helpers(unittest.TestCase):
    def test_sanitize_note(self):
        self.assertEqual(sanitize_note('parked: "CAPTCHA", retry\nlater'), "parked: CAPTCHA - retry later")

    def test_norm_company(self):
        self.assertEqual(norm_company("RTX Corporation"), "rtx")
        self.assertEqual(norm_company("Base Power Company"), "base power")
        self.assertEqual(norm_company("Rocket Lab USA, Inc."), "rocket lab")

    def test_archive_slug(self):
        self.assertEqual(archive_slug("Base Power", "Hardware Engineering Intern"),
                         "base_power_hardware_engineering_intern")
        self.assertEqual(archive_slug("S&C Electric", "Intern (Summer 2027)"), "s_c_electric_intern_summer_2027")

    def test_norm_url(self):
        self.assertEqual(norm_url("https://Job-Boards.greenhouse.io/atoms/jobs/8869094002/?utm_source=x#apply"),
                         "https://job-boards.greenhouse.io/atoms/jobs/8869094002")
        self.assertEqual(norm_url("https://www.hrt.com/careers/job/?gh_jid=7899574&ref=Simplify"),
                         "https://www.hrt.com/careers/job?gh_jid=7899574")


class TrackerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.path = self.tmp / "t.csv"
        self.path.write_text(TRACKER_HEADER + ROW_ATOMS + ROW_MILL + ROW_OLD, encoding="utf-8")
        self.t = Tracker(self.path)

    def test_reads_quoted_fields(self):
        roles = [r["role"] for r in self.t.rows()]
        self.assertIn("Electrical Engineering Intern, Summer 2027", roles)

    def test_keys_and_sources(self):
        self.assertIn("atoms_electrical-engineering-intern", self.t.keys())
        self.assertIn("https://job-boards.greenhouse.io/mill/jobs/4737766005", self.t.sources())

    def test_posting_ids_from_sources(self):
        self.assertIn("greenhouse.atoms.8869094002", self.t.posting_ids())
        self.assertIn("greenhouse.mill.4737766005", self.t.posting_ids())
        self.assertNotIn(None, self.t.posting_ids())
        self.t.upsert({"date": "2026-10-11", "company": "X", "role": "Y", "status": "applied",
                       "source": "https://boards.greenhouse.io/embed/job_app?for=x&token=77"})
        self.assertIn("greenhouse.x.77", self.t.posting_ids())

    def test_append_new_row(self):
        res = self.t.upsert({"date": "2026-10-15", "company": "Zoox", "role": "EE Intern", "status": "applied",
                             "fit_rating": "70", "notes": "autopilot 2026-10-15 submitted"})
        self.assertEqual(res, "appended")
        last = self.path.read_text(encoding="utf-8").splitlines()[-1]
        self.assertTrue(last.startswith("2026-10-15,Zoox,,EE Intern,"))

    def test_update_open_row_only_touches_that_line(self):
        before = self.path.read_text(encoding="utf-8").splitlines(keepends=True)
        res = self.t.upsert({"date": "2026-10-15", "company": "mill",
                             "role": "electrical engineering intern, summer 2027",
                             "status": "applied", "notes": "autopilot 2026-10-15 submitted"})
        self.assertEqual(res, "updated")
        after = self.path.read_text(encoding="utf-8").splitlines(keepends=True)
        self.assertEqual(len(before), len(after))
        changed = [i for i, (a, b) in enumerate(zip(before, after)) if a != b]
        self.assertEqual(changed, [2])
        mill = [r for r in Tracker(self.path).rows() if r["company"] == "Mill"][0]
        self.assertEqual(mill["status"], "applied")
        self.assertEqual(mill["notes"], "note; autopilot 2026-10-15 submitted")
        self.assertEqual(mill["cv_file"], "cv/m.tex")

    def test_status_never_moves_backwards(self):
        res = self.t.upsert({"company": "Atoms", "role": "Electrical Engineering Intern", "status": "drafted"})
        self.assertEqual(res, "unchanged")
        atoms = [r for r in Tracker(self.path).rows() if r["company"] == "Atoms"][0]
        self.assertEqual(atoms["status"], "applied")

    def test_final_row_gets_new_row(self):
        res = self.t.upsert({"date": "2026-10-15", "company": "Helion", "role": "EE Intern", "status": "applied"})
        self.assertEqual(res, "appended")

    def test_submitted_dates_and_autopilot_count(self):
        self.t.upsert({"date": "2026-10-15", "company": "Zoox", "role": "A", "status": "applied",
                       "notes": "autopilot 2026-10-15 submitted"})
        self.t.upsert({"date": "2026-10-15", "company": "Zoox", "role": "B", "status": "drafted",
                       "notes": "autopilot 2026-10-15 parked"})
        self.assertEqual(self.t.submitted_dates("zoox"), ["2026-10-15"])
        self.assertEqual(self.t.submitted_dates("Mill"), [])          # drafted does not count
        self.assertEqual(self.t.submitted_dates("Helion"), ["2025-01-01"])  # rejected was submitted
        self.assertEqual(self.t.autopilot_count("2026-10-15"), 1)

    def test_verify_manually_rows_count_as_submitted(self):
        self.t.upsert({"date": "2026-10-15", "company": "Zoox", "role": "C", "status": "drafted",
                       "notes": "autopilot 2026-10-15 VERIFY MANUALLY - no confirmation within 30s"})
        self.t.upsert({"date": "2026-10-15", "company": "Zoox", "role": "D", "status": "drafted",
                       "notes": "autopilot 2026-10-15 parked - unknown required field: Why us?"})
        self.t.upsert({"date": "2026-10-15", "company": "Zoox", "role": "E", "status": "drafted",
                       "notes": "VERIFY MANUALLY by hand note"})                   # not an autopilot row
        self.assertEqual(self.t.submitted_dates("Zoox"), ["2026-10-15"])
        self.assertEqual(self.t.autopilot_count("2026-10-15"), 1)

    def test_verify_manually_dated_by_its_note_when_the_row_is_older(self):
        # A row parked on 10-12 whose later run clicked on 10-15 keeps date 10-12 (drafted -> drafted).
        self.t.upsert({"date": "2026-10-12", "company": "Zoox", "role": "C", "status": "drafted",
                       "notes": "autopilot 2026-10-12 parked - schema unavailable"})
        self.t.upsert({"date": "2026-10-15", "company": "Zoox", "role": "C", "status": "drafted",
                       "notes": "autopilot 2026-10-15 VERIFY MANUALLY - no confirmation within 30s"})
        self.assertEqual(self.t.autopilot_count("2026-10-15"), 1)
        self.assertEqual(self.t.autopilot_count("2026-10-12"), 0)
        self.assertEqual(self.t.submitted_dates("Zoox"), ["2026-10-15"])

    def test_note_with_comma_is_sanitized_on_write(self):
        self.t.upsert({"date": "2026-10-15", "company": "Zoox", "role": "A", "status": "drafted",
                       "notes": "parked: CAPTCHA, retry"})
        self.assertIn("parked: CAPTCHA - retry", self.path.read_text(encoding="utf-8"))


MIXED_ENDINGS = (TRACKER_HEADER.encode("utf-8")
                 + ROW_ATOMS.encode("utf-8")                              # LF
                 + ROW_MILL.rstrip("\n").encode("utf-8") + b"\r\n"        # CRLF
                 + ROW_OLD.rstrip("\n").encode("utf-8") + b"\r\n")        # CRLF


class LineEndingTests(unittest.TestCase):
    def setUp(self):
        self.path = Path(tempfile.mkdtemp()) / "t.csv"
        self.path.write_bytes(MIXED_ENDINGS)
        self.t = Tracker(self.path)

    def _changed_indexes(self, before: bytes, after: bytes) -> list:
        b = before.splitlines(keepends=True)
        a = after.splitlines(keepends=True)
        self.assertEqual(len(b), len(a))
        return [i for i, (x, y) in enumerate(zip(b, a)) if x != y]

    def test_crlf_row_update_keeps_every_other_byte(self):
        before = self.path.read_bytes()
        res = self.t.upsert({"company": "Mill", "role": "Electrical Engineering Intern, Summer 2027",
                             "status": "applied", "notes": "autopilot 2026-10-15 submitted"})
        self.assertEqual(res, "updated")
        after = self.path.read_bytes()
        self.assertEqual(self._changed_indexes(before, after), [2])
        self.assertTrue(after.splitlines(keepends=True)[2].endswith(b"\r\n"))
        for r in Tracker(self.path).rows():
            for value in r.values():
                self.assertNotIn("\r", value)

    def test_lf_row_update_keeps_every_other_byte(self):
        before = self.path.read_bytes()
        res = self.t.upsert({"company": "Atoms", "role": "Electrical Engineering Intern", "status": "interview"})
        self.assertEqual(res, "updated")
        after = self.path.read_bytes()
        self.assertEqual(self._changed_indexes(before, after), [1])
        self.assertTrue(after.splitlines(keepends=True)[1].endswith(b"\n"))
        self.assertFalse(after.splitlines(keepends=True)[1].endswith(b"\r\n"))
        for r in Tracker(self.path).rows():
            for value in r.values():
                self.assertNotIn("\r", value)

    def test_appended_row_uses_lf(self):
        self.t.upsert({"date": "2026-10-15", "company": "Zoox", "role": "EE Intern", "status": "applied"})
        self.assertTrue(self.path.read_bytes().endswith(b"\n"))
        self.assertNotIn(b"\r", self.path.read_bytes().splitlines(keepends=True)[-1])


class StatusRuleTests(unittest.TestCase):
    def _tracker(self, *rows: str) -> tuple:
        path = Path(tempfile.mkdtemp()) / "t.csv"
        path.write_text(TRACKER_HEADER + "".join(rows), encoding="utf-8")
        return path, Tracker(path)

    def test_drafted_advance_sets_date_and_counts(self):
        path, t = self._tracker(ROW_MILL)
        res = t.upsert({"date": "2026-10-15", "company": "Mill",
                        "role": "Electrical Engineering Intern, Summer 2027",
                        "status": "applied", "notes": "autopilot"})
        self.assertEqual(res, "updated")
        mill = [r for r in Tracker(path).rows() if r["company"] == "Mill"][0]
        self.assertEqual(mill["date"], "2026-10-15")
        self.assertEqual(Tracker(path).autopilot_count("2026-10-15"), 1)

    def test_advance_without_date_uses_today(self):
        path, t = self._tracker(ROW_MILL)
        t.upsert({"company": "Mill", "role": "Electrical Engineering Intern, Summer 2027", "status": "applied"})
        mill = [r for r in Tracker(path).rows() if r["company"] == "Mill"][0]
        self.assertNotEqual(mill["date"], "2026-10-10")

    def test_non_drafted_update_keeps_date(self):
        path, t = self._tracker(ROW_ATOMS)
        t.upsert({"date": "2026-10-15", "company": "Atoms", "role": "Electrical Engineering Intern",
                  "status": "interview"})
        atoms = [r for r in Tracker(path).rows() if r["company"] == "Atoms"][0]
        self.assertEqual(atoms["date"], "2026-10-10")

    def test_status_compared_case_insensitively(self):
        row = "2026-10-10,Zoox,,EE Intern,internship,online,Applied,,,,,,,\n"
        path, t = self._tracker(row)
        before = path.read_bytes()
        res = t.upsert({"company": "Zoox", "role": "EE Intern", "status": "drafted"})
        self.assertEqual(res, "unchanged")
        self.assertEqual(path.read_bytes(), before)

    def test_unknown_open_status_never_goes_back_to_drafted(self):
        row = "2026-10-10,Zoox,,EE Intern,internship,online,waiting,,,,,,,\n"
        path, t = self._tracker(row)
        before = path.read_bytes()
        res = t.upsert({"company": "Zoox", "role": "EE Intern", "status": "drafted"})
        self.assertEqual(res, "unchanged")
        self.assertEqual(path.read_bytes(), before)

    def test_unknown_open_status_updates_to_applied(self):
        row = "2026-10-10,Zoox,,EE Intern,internship,online,waiting,,,,,,,\n"
        path, t = self._tracker(row)
        res = t.upsert({"date": "2026-10-15", "company": "Zoox", "role": "EE Intern", "status": "applied"})
        self.assertEqual(res, "updated")
        zoox = Tracker(path).rows()[0]
        self.assertEqual(zoox["status"], "applied")

    def test_repeated_note_is_not_appended(self):
        path, t = self._tracker(ROW_ATOMS)
        before = path.read_bytes()
        res = t.upsert({"company": "Atoms", "role": "Electrical Engineering Intern",
                        "status": "applied", "notes": "SF onsite; $50/hr"})
        self.assertEqual(res, "unchanged")
        self.assertEqual(path.read_bytes(), before)


class SeenAccounts(unittest.TestCase):
    def test_seen_roundtrip(self):
        p = Path(tempfile.mkdtemp()) / "seen.json"
        s = Seen(p)
        s.add("k1", date="2026-10-15", score=40, outcome="below_threshold")
        s.save()
        self.assertTrue(Seen(p).has("k1"))
        self.assertFalse(Seen(p).has("k2"))
        self.assertFalse(Seen(p).retryable("k1"))

    def test_errors_retry_three_times(self):
        s = Seen(Path(tempfile.mkdtemp()) / "seen.json")
        s.add("k", outcome="error", attempts=2)
        self.assertTrue(s.retryable("k"))
        s.add("k", outcome="error", attempts=3)
        self.assertFalse(s.retryable("k"))

    def test_accounts_upsert(self):
        p = Path(tempfile.mkdtemp()) / "accounts.csv"
        a = Accounts(p)
        a.set("nvidia", "https://nvidia.wd5.myworkdayjobs.com/x", "pending-verify")
        a.set("nvidia", "https://nvidia.wd5.myworkdayjobs.com/x", "active")
        self.assertEqual(Accounts(p).get("nvidia")["status"], "active")
        self.assertEqual(len(p.read_text().splitlines()), 2)   # header + one row
        self.assertNotIn("password", p.read_text().lower())

    def test_accounts_write_failure_keeps_the_old_file(self):
        from unittest import mock
        p = Path(tempfile.mkdtemp()) / "accounts.csv"
        a = Accounts(p)
        a.set("nvidia", "https://nvidia.wd5.myworkdayjobs.com/x", "active")
        before = p.read_bytes()
        with mock.patch("autopilot.ledger.csv.DictWriter.writerows", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                a.set("intel", "https://intel.wd1.myworkdayjobs.com/y", "pending-verify")
        self.assertEqual(p.read_bytes(), before)            # never truncated mid-write
        self.assertEqual([x.name for x in p.parent.iterdir()], ["accounts.csv"])
