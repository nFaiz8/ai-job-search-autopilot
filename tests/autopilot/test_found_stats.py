import json
import tempfile
import unittest
from collections import Counter
from pathlib import Path

from autopilot import found as fnd
from tests.autopilot.helpers import make_root


class SameDayStats(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.s = make_root(Path(self.tmp.name))

    def tearDown(self):
        self.tmp.cleanup()

    def test_rerun_same_day_does_not_double_scanned(self):
        day = "2026-11-22"
        fnd.save(self.s.found, {
            "a": {"key": "a", "fit": 80, "found": day},
            "b": {"key": "b", "fit": 50, "found": day},
            "c": {"key": "c", "fit": 65, "found": "2026-11-21"},
        })
        fnd.write_stats(self.s, day, {"scanned": 2655, "new": 230, "evaluated": 60, "vetoed": 1, "ineligible": 10,
                                      "below_threshold": 5, "deferred": 170, "errors": 3}, Counter({"Unpaid or credit-only": 2}))
        out = fnd.write_stats(self.s, day, {"scanned": 2655, "new": 158, "evaluated": 76, "vetoed": 0, "ineligible": 20,
                                            "below_threshold": 9, "deferred": 0, "errors": 22}, Counter({"Unpaid or credit-only": 1}))
        self.assertEqual((out["scanned"], out["new"]), (2655, 230))           # boards snapshot: not summed
        self.assertEqual((out["evaluated"], out["ineligible"], out["below_threshold"]), (136, 30, 14))  # per job: summed
        self.assertEqual((out["deferred"], out["errors"]), (0, 22))           # latest run only
        self.assertEqual(out["found"], 2)                                     # counted from found.json for the day
        self.assertEqual(out["fit_buckets"], {"strong": 1, "medium": 0, "weak": 1})
        self.assertEqual(out["top_reasons_filtered"], [{"reason": "Unpaid or credit-only", "count": 3}])
        self.assertEqual(json.loads(fnd.stats_path(self.s, day).read_text())["scanned"], 2655)

    def test_older_raw_reasons_merge_into_categories(self):
        day = "2026-11-22"
        path = fnd.stats_path(self.s, day)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"top_reasons_filtered": [
            {"reason": "requires an active secret clearance for this role", "count": 1},
            {"reason": "requires a phd in electrical engineering", "count": 2}]}))
        out = fnd.write_stats(self.s, day, {}, Counter({"Requires MS/PhD": 1}))
        self.assertEqual(out["top_reasons_filtered"], [{"reason": "Requires MS/PhD", "count": 3},
                                                       {"reason": "Clearance or citizenship rule", "count": 1}])


class ReasonCategoryTests(unittest.TestCase):
    def test_free_text_maps_to_categories(self):
        cases = {
            "veto: Company builds weapons systems": "Weapons or defense work",
            "Requires an active TS clearance": "Clearance or citizenship rule",
            "Requires PhD in electrical engineering with 8+ years": "Requires MS/PhD",
            "Requires bachelor's plus 5+ years of experience": "Too much experience required",
            "Location gate: onsite full-time role in Wilmington North Carolina": "Location",
            "Posting requires bilingual English/Spanish": "Language requirement",
            "Will not have graduated during summer of 2027": "Degree timing (graduation date)",
            "Unpaid volunteer position": "Unpaid or credit-only",
            "": "Other",
            "something nobody anticipated": "Other",
            "Requires MS/PhD": "Requires MS/PhD",
        }
        for text, label in cases.items():
            self.assertEqual(fnd.short_reason(text), label, text)

    def test_record_and_roundtrip(self):
        from types import SimpleNamespace as NS
        tmp = Path(tempfile.mkdtemp())
        cand = NS(company="Atoms", title="EE Intern", location="Austin, TX", url="https://x/1", source="sweep")
        ev = NS(location="", salary="$30/hr", work_mode="onsite", requirements=["EE major"], score=71,
                summary="good", deadline=None, sector="hardware", role_type="internship")
        rec = fnd.record("k", cand, ev, "2026-11-22")
        self.assertEqual((rec["location"], rec["fit"], rec["decision"]), ("Austin, TX", 71, None))
        fnd.save(tmp / "f.json", {"k": rec})
        self.assertEqual(fnd.load(tmp / "f.json"), {"k": rec})
        self.assertEqual(fnd.load(tmp / "missing.json"), {})


if __name__ == "__main__":
    unittest.main()
