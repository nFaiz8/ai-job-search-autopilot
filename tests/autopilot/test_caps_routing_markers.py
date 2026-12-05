import json
import tempfile
import unittest
from datetime import date
from pathlib import Path

from autopilot.caps import company_cap_ok, daily_cap_ok, load_caps, record_cap, record_found_caps
from autopilot.ledger import Tracker
from autopilot.markers import Markers
from autopilot.models import Evaluation
from autopilot.routing import Route, route
from tests.autopilot.helpers import TRACKER_HEADER


def tracker_with(rows: str) -> Tracker:
    p = Path(tempfile.mkdtemp()) / "t.csv"
    p.write_text(TRACKER_HEADER + rows, encoding="utf-8")
    return Tracker(p)


class Caps(unittest.TestCase):
    def setUp(self):
        self.caps_path = Path(tempfile.mkdtemp()) / "caps.json"
        self.caps_path.write_text(json.dumps({
            "Waymo": {"max": 5, "window_days": 60}, "Zipline": {"max": 3, "window_days": 30},
            "Hudson River Trading": {"max": 1, "window_days": None}}))
        self.caps = load_caps(self.caps_path)

    def test_rolling_window(self):
        rows = "".join(f"2026-10-0{i},Zipline,,Role {i},,,applied,,,,,,,\n" for i in (1, 2, 3))
        t = tracker_with(rows)
        ok, why = company_cap_ok("Zipline", t, self.caps, date(2026, 10, 15))
        self.assertFalse(ok)
        self.assertIn("3/30", why)
        ok, _ = company_cap_ok("Zipline", t, self.caps, date(2026, 11, 5))   # 10-01..10-03 fall out
        self.assertTrue(ok)

    def test_lifetime_cap_and_uncapped_company(self):
        t = tracker_with("2026-01-01,Hudson River Trading,,HW Intern,,,rejected,,,,,,,\n")
        self.assertFalse(company_cap_ok("Hudson River Trading", t, self.caps, date(2026, 10, 15))[0])
        self.assertTrue(company_cap_ok("Atoms", t, self.caps, date(2026, 10, 15))[0])

    def test_drafted_rows_do_not_count(self):
        rows = "".join(f"2026-10-1{i},Waymo,,R{i},,,drafted,,,,,,,\n" for i in range(5))
        self.assertTrue(company_cap_ok("Waymo LLC", tracker_with(rows), self.caps, date(2026, 10, 15))[0])

    def test_every_company_stops_at_ten(self):
        rows = lambda n: "".join(f"2025-01-01,Atoms,hw,r{i},internship,online,applied,,,,,,\n" for i in range(n))
        day = date(2026, 12, 3)
        self.assertTrue(company_cap_ok("Atoms", tracker_with(rows(9)), {}, day)[0])
        self.assertFalse(company_cap_ok("Atoms", tracker_with(rows(10)), {}, day)[0])
        self.assertFalse(company_cap_ok("Atoms", tracker_with(rows(9)), {}, day, extra=1)[0])
        # a stated limit with a window does not lift the total of ten
        self.assertFalse(company_cap_ok("Atoms", tracker_with(rows(10)), {"atoms": (12, 30)}, day)[0])

    def test_daily_cap(self):
        rows = "".join(f"2026-10-15,C{i},,R,,,applied,,,autopilot 2026-10-15 submitted,,,,\n" for i in range(3))
        t = tracker_with(rows)
        self.assertFalse(daily_cap_ok(t, date(2026, 10, 15), 3)[0])
        self.assertTrue(daily_cap_ok(t, date(2026, 10, 15), 4)[0])



class RecordCap(unittest.TestCase):
    TODAY = date(2026, 11, 22)

    def setUp(self):
        self.path = Path(tempfile.mkdtemp()) / "company-caps.json"
        self.logs = []

    def rec(self, company, n, w, quote="q"):
        return record_cap(self.path, company, n, w, quote, self.TODAY, log=self.logs.append)

    def raw(self):
        return json.loads(self.path.read_text())

    def test_new_entry_with_source_and_date(self):
        self.assertEqual(self.rec("Wing", 4, 30, "up to 4 applications in 30 days"), (4, 30))
        self.assertEqual(self.raw()["Wing"], {"max": 4, "window_days": 30,
                                              "source": "up to 4 applications in 30 days", "found": "2026-11-22"})
        self.assertEqual(load_caps(self.path)["wing"], (4, 30))

    def test_missing_file_is_created(self):
        self.assertFalse(self.path.exists())
        self.rec("Astranis", 2, None)
        self.assertEqual(load_caps(self.path)["astranis"], (2, None))

    def test_stricter_merge_lowers_max_and_lengthens_window(self):
        self.path.write_text(json.dumps({"Wing": {"max": 5, "window_days": 30}}))
        self.assertEqual(self.rec("Wing Inc", 4, 60), (4, 60))      # same company under another spelling: same key
        self.assertEqual(list(self.raw()), ["Wing"])
        self.assertEqual(load_caps(self.path)["wing"], (4, 60))

    def test_never_loosens_and_leaves_hand_entry_untouched(self):
        original = {"Wing": {"max": 2, "window_days": None}}
        self.path.write_text(json.dumps(original))
        self.assertEqual(self.rec("Wing", 4, 30), (2, None))
        self.assertEqual(self.raw(), original)

    def test_null_window_is_strictest(self):
        self.path.write_text(json.dumps({"A": {"max": 3, "window_days": 30}}))
        self.assertEqual(self.rec("A", 3, None), (3, None))
        self.assertEqual(self.rec("A", 3, 90), (3, None))

    def test_other_companies_and_unknown_keys_survive_and_load_ignores_them(self):
        self.path.write_text(json.dumps({"Waymo": {"max": 5, "window_days": 60, "note": "hand"},
                                         "Zip": {"max": 3, "window_days": 30}}))
        self.rec("Waymo", 4, 60)
        raw = self.raw()
        self.assertEqual(raw["Zip"], {"max": 3, "window_days": 30})
        self.assertEqual(raw["Waymo"]["note"], "hand")
        self.assertEqual(load_caps(self.path)["waymo"], (4, 60))

    def test_malformed_file_fails_safe_and_is_not_overwritten(self):
        self.path.write_text("{nope")
        self.assertIsNone(self.rec("Wing", 4, 30))
        self.assertEqual(self.path.read_text(), "{nope")
        self.assertTrue(self.logs)
        self.path.write_text("[1]")
        self.assertIsNone(self.rec("Wing", 4, 30))

    def test_malformed_existing_rule_or_bad_input_is_skipped(self):
        self.path.write_text(json.dumps({"Wing": {"max": "x"}}))
        self.assertIsNone(self.rec("Wing", 4, 30))
        for bad in ((0, 30), (True, 30), (4, 0), ("4", None), (4, "30")):
            self.assertIsNone(self.rec("Other", *bad))
        self.assertIsNone(self.rec("", 4, 30))
        self.assertNotIn("Other", self.raw())

    def test_found_caps_skip_role_scope_default_to_company(self):
        got = record_found_caps(self.path, "Astranis", [
            {"max": 1, "window_days": None, "scope": "role", "quote": "once per role"},
            {"max": 3, "window_days": 30, "quote": "no scope: company"},
            {"max": 2, "window_days": 7, "scope": "company", "quote": "x"}, "junk"], self.TODAY, log=self.logs.append)
        self.assertEqual(got["role"], 1)
        self.assertEqual(load_caps(self.path)["astranis"], (2, 30))

    def test_in_run_extra_counts_toward_cap(self):
        caps = {"wing": (2, 30)}
        t = tracker_with("2026-11-20,Wing,,R1,,,applied,,,,,,,\n")
        self.assertTrue(company_cap_ok("Wing", t, caps, self.TODAY)[0])
        self.assertFalse(company_cap_ok("Wing", t, caps, self.TODAY, extra=1)[0])


class Routing(unittest.TestCase):
    def ev(self, **kw):
        return Evaluation(**{"key": "k", "score": 75, "veto": "pass", **kw})

    def test_table(self):
        self.assertEqual(route(self.ev(veto="fail", veto_reason="DoD"), "greenhouse")[0], Route.DROP)
        self.assertEqual(route(self.ev(eligible=False, ineligible_reason="unpaid"), "lever")[0], Route.DROP)
        self.assertEqual(route(self.ev(score=44), "lever")[0], Route.BELOW)
        self.assertEqual(route(self.ev(score=45), "greenhouse")[0], Route.AUTO)
        for ats in ("lever", "ashby"):
            r, why = route(self.ev(score=90), ats)
            self.assertEqual(r, Route.NEEDS_ACCOUNT)
            self.assertIn("Chrome stage", why)
        self.assertEqual(route(self.ev(veto="flag", veto_reason="civil unit"), "lever")[0], Route.PARK)
        self.assertEqual(route(self.ev(), "other")[0], Route.NEEDS_ACCOUNT)
        self.assertEqual(route(self.ev(), "workday")[0], Route.AUTO)

    def test_ats_match_is_case_and_space_insensitive(self):
        self.assertEqual(route(self.ev(), "Greenhouse")[0], Route.AUTO)
        self.assertEqual(route(self.ev(), " Workday ")[0], Route.AUTO)
        self.assertEqual(route(self.ev(), " Lever ")[0], Route.NEEDS_ACCOUNT)


class MarkerTests(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp()) / "markers"

    def test_stale_marker_blocks_forever(self):
        Markers(self.dir).begin("k1", "https://x")
        reason = Markers(self.dir).blocked("k1")           # a later run, new instance
        self.assertIn("verify manually", reason)

    def test_done_blocks_as_duplicate(self):
        m = Markers(self.dir)
        m.begin("k1", "u")
        m.done("k1")
        self.assertIn("already submitted", Markers(self.dir).blocked("k1"))

    def test_clear_unblocks(self):
        m = Markers(self.dir)
        m.begin("k1", "u")
        m.clear("k1")
        self.assertIsNone(m.blocked("k1"))

    def test_second_begin_on_same_key_raises(self):
        m = Markers(self.dir)
        m.begin("k1", "u")
        with self.assertRaises(FileExistsError):
            m.begin("k1", "u")
        with self.assertRaises(FileExistsError):
            Markers(self.dir).begin("k1", "u")

    def test_done_without_begin_still_blocks(self):
        m = Markers(self.dir)
        m.done("k2")
        self.assertIn("already submitted", m.blocked("k2"))

    LEVER = "https://jobs.lever.co/acme/0b4c1f2e-1a2b-4c3d-9e8f-001122334455"

    def test_posting_marker_blocks_other_key_for_same_posting(self):
        m = Markers(self.dir)
        m.begin("acme_ee-intern", self.LEVER)
        other = self.LEVER + "/apply?lever-source=Simplify"
        self.assertIsNone(m.blocked("acme_ee-intern-summer-2027"))          # key only: different key
        self.assertIn("outcome unknown", m.blocked("acme_ee-intern-summer-2027", other))
        with self.assertRaises(FileExistsError):
            m.begin("acme_ee-intern-summer-2027", other)
        self.assertFalse((self.dir / "acme_ee-intern-summer-2027.submitting").exists())   # rolled back
        m.done("acme_ee-intern")
        self.assertIn("already submitted", Markers(self.dir).blocked("acme_ee-intern-summer-2027", other))

    def test_clear_removes_the_posting_marker_too(self):
        m = Markers(self.dir)
        m.begin("k1", self.LEVER)
        m.clear("k1")
        self.assertIsNone(m.blocked("k2", self.LEVER))
        m.begin("k1", self.LEVER)
        m.done("k1")
        m.clear("k1")
        self.assertIsNone(m.blocked("k2", self.LEVER))

    def test_unknown_url_uses_key_marker_only(self):
        m = Markers(self.dir)
        m.begin("k1", "https://example.com/job/1")
        self.assertEqual(sorted(p.name for p in self.dir.iterdir()), ["k1.submitting"])
        self.assertIsNone(m.blocked("k2", "https://example.com/job/1"))

    def test_keys_that_could_escape_the_directory_are_rejected(self):
        m = Markers(self.dir)
        for bad in ("../x", "a/b", "", ".", ".."):
            with self.subTest(key=bad):
                with self.assertRaises(ValueError):
                    m.begin(bad, "u")
                with self.assertRaises(ValueError):
                    m.blocked(bad)
        self.assertEqual(list(self.dir.iterdir()), [])


class CapEdges(unittest.TestCase):
    TODAY = date(2026, 10, 15)

    def caps(self, body: dict) -> dict:
        p = Path(tempfile.mkdtemp()) / "caps.json"
        p.write_text(json.dumps(body))
        return load_caps(p)

    def test_rolling_window_boundary_is_exclusive(self):
        caps = self.caps({"Zipline": {"max": 3, "window_days": 30}})
        for days_back, blocked in ((29, True), (30, False), (31, False)):
            with self.subTest(days_back=days_back):
                day = date.fromordinal(self.TODAY.toordinal() - days_back).isoformat()
                t = tracker_with("".join(f"{day},Zipline,,R{i},,,applied,,,,,,,\n" for i in range(3)))
                self.assertEqual(company_cap_ok("Zipline", t, caps, self.TODAY)[0], not blocked)

    def test_unparseable_date_counts_against_the_cap(self):
        caps = self.caps({"Zipline": {"max": 3, "window_days": 30}})
        rows = ("10/10/2026,Zipline,,R1,,,applied,,,,,,,\n"
                "2026-10-1,Zipline,,R2,,,applied,,,,,,,\n"
                "2026-10-10,Zipline,,R3,,,applied,,,,,,,\n")
        ok, why = company_cap_ok("Zipline", tracker_with(rows), caps, self.TODAY)
        self.assertFalse(ok)
        self.assertIn("3 used", why)

    def test_company_without_caps_entry_is_ok(self):
        caps = self.caps({"Zipline": {"max": 1, "window_days": 30}})
        t = tracker_with("2026-10-10,Zipline,,R,,,applied,,,,,,,\n")
        self.assertEqual(company_cap_ok("Atoms", t, caps, self.TODAY), (True, ""))

    def test_load_caps_rejects_non_int_max(self):
        for bad in ("5", 5.0, True, None):
            with self.subTest(max=bad):
                with self.assertRaises(ValueError):
                    self.caps({"Zipline": {"max": bad, "window_days": 30}})

    def test_load_caps_rejects_bad_window(self):
        for bad in ("30", 30.5, True):
            with self.subTest(window_days=bad):
                with self.assertRaises(ValueError):
                    self.caps({"Zipline": {"max": 3, "window_days": bad}})

    def test_load_caps_accepts_null_window(self):
        caps = self.caps({"HRT": {"max": 1, "window_days": None}})
        self.assertEqual(caps, {"hrt": (1, None)})
