"""Optional sources (curated Workday, USAJobs) and search-only mode: off / skipped by default, wired when enabled."""
import json
import os
import tempfile
import unittest
from collections import Counter
from datetime import date
from pathlib import Path
from unittest import mock

from autopilot import found as fnd
from autopilot import paths
from autopilot.denylist import DenyList
from autopilot.ledger import Seen, Tracker
from autopilot.models import Candidate, Evaluation
from autopilot.pipeline import Deps, _search_only, run_all
from autopilot.scrape import _not_abroad, scrape
from tests.autopilot.helpers import make_root
from tests.autopilot.test_scrape import GH, fake_runner
from tests.autopilot.test_usajobs_search import CREDS, FakeApi, item
from tests.autopilot.test_workday_search import CO, FakeSite, post


def usajobs_item(oid, title="Student Trainee (Electronics Engineering)", **kw):
    return item(oid, title=title, **kw)


class ScrapeOptionalSources(unittest.TestCase):
    def setUp(self):
        self.s = make_root(Path(tempfile.mkdtemp()))
        for p in (mock.patch("autopilot.scrape.SWEEP", False),
                  mock.patch.dict(os.environ, {"AUTOPILOT_USAJOBS": "1", "AUTOPILOT_WORKDAY": "1"})):
            p.start()
            self.addCleanup(p.stop)

    def run_scrape(self, ats=(GH,), **kw):
        return scrape(self.s, fake_runner([], list(ats)), Tracker(self.s.tracker), Seen(self.s.seen),
                      DenyList.load(self.s), **kw)

    def test_default_run_skips_usajobs_without_credentials_and_changes_nothing(self):
        with self.assertLogs("autopilot.scrape", "INFO") as cm, \
                mock.patch("autopilot.usajobs_search.get_credentials", return_value=None):
            cands, stats = self.run_scrape()
        self.assertEqual([c.source for c in cands], ["ats-boards"])
        self.assertEqual(sum("usajobs: no credentials" in m for m in cm.output), 1)       # one log line
        self.assertEqual(set(stats), {"sweep", "simplify", "ats_boards", "denied", "known", "new", "off_target"} |
                         {"usajobs", "usajobs_failed", "usajobs_skipped", "workday", "workday_sites_failed",
                          "workday_sites_partial", "cross_source_dupes", "off_location"})  # skipped is reported
        self.assertEqual(stats["usajobs_skipped"], 1)
        self.assertFalse(self.s.source_cache.exists())                                     # nothing written

    def test_flags_turn_sources_off_without_touching_credentials(self):
        with mock.patch.dict(os.environ, {"AUTOPILOT_USAJOBS": "0", "AUTOPILOT_WORKDAY": "0"}), \
                mock.patch("autopilot.usajobs_search.get_credentials", side_effect=AssertionError("Keychain read")):
            cands, stats = self.run_scrape()
        self.assertEqual(len(cands), 1)
        self.assertNotIn("usajobs", stats)

    def test_usajobs_candidates_cached_filtered_and_deduped(self):
        api = FakeApi({"series": [usajobs_item(1), usajobs_item(2, title="Budget Analyst"),
                                  usajobs_item(3, locs=("Okinawa, Japan",)),
                                  usajobs_item(4, title="Electrical Engineering Intern", org="Atoms")]})
        cands, stats = self.run_scrape(usajobs_http=api, usajobs_creds=lambda: CREDS)
        by_src = {c.source_id: c for c in cands}
        self.assertEqual(set(by_src), {"greenhouse:atoms:111", "usajobs:1"})   # 2 off target, 3 abroad, 4 = ATS copy
        self.assertEqual((stats["usajobs"], stats["cross_source_dupes"]), (3, 1))   # #3 is dropped inside the source
        cache = json.loads(self.s.source_cache.read_text())
        self.assertIn("usajobs:1", cache)
        self.assertNotIn("secret-key", json.dumps(cache))

    def test_curated_workday_sites_feed_scrape(self):
        self.s.workday_companies.write_text(json.dumps([{"name": "Acme Electronics", "url": CO["url"],
                                                         "tenant": "acme", "site": "AcmeCareers"}]))
        rows = [post(1, title="Hardware Engineering Intern"), post(2, title="Marketing Intern", loc="Remote, Netherlands"),
                post(3, title="RF Engineering Intern", loc="Remote, Netherlands")]
        cands, stats = self.run_scrape(ats=(), workday_http=FakeSite({"": rows}), usajobs_creds=lambda: None)
        self.assertEqual([c.title for c in cands], ["Hardware Engineering Intern"])
        self.assertEqual((stats["workday"], stats["off_location"]), (3, 1))

    def test_empty_default_workday_config_is_a_noop(self):
        self.s.workday_companies.write_text("[]")
        http = mock.Mock(side_effect=AssertionError("network"))
        cands, stats = self.run_scrape(workday_http=http, usajobs_creds=lambda: None)
        self.assertEqual(len(cands), 1)
        http.assert_not_called()

    def test_not_abroad(self):
        for t in ("", "3 Locations", "Austin, TX", "Remote - US or Canada", "Anywhere in the U.S."):
            self.assertTrue(_not_abroad(t), t)
        for t in ("Remote, Netherlands", "Bangalore, IN", "Okinawa, Japan"):
            self.assertFalse(_not_abroad(t), t)


class SearchOnly(unittest.TestCase):
    def test_off_by_default(self):
        self.assertIn("AUTOPILOT_SEARCH_ONLY", Path(paths.__file__).read_text())
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("AUTOPILOT_SEARCH_ONLY", None)
            import importlib
            self.assertFalse(importlib.reload(paths).SEARCH_ONLY)
        with mock.patch.dict(os.environ, {"AUTOPILOT_SEARCH_ONLY": "1"}):
            import importlib
            self.assertTrue(importlib.reload(paths).SEARCH_ONLY)
        os.environ.pop("AUTOPILOT_SEARCH_ONLY", None)
        import importlib
        importlib.reload(paths)

    def deps(self, dry=False):
        s = make_root(Path(tempfile.mkdtemp()))
        s.dry_run = dry
        return Deps(settings=s, tracker=Tracker(s.tracker), seen=Seen(s.seen), deny=DenyList.load(s), caps={},
                    markers=None, accounts=None, runner=None, claude=None, browser=None, adapter_for=None,
                    find_link=None, today=date(2026, 11, 22))

    def cand(self, n, title="EE Intern"):
        return Candidate(company="Atoms", title=f"{title} {n}", location="Austin, TX",
                         url=f"https://job-boards.greenhouse.io/atoms/jobs/{n}", source="ats-boards",
                         source_id=f"greenhouse:atoms:{n}")

    def test_records_qualifiers_only_and_never_drafts(self):
        d = self.deps()
        scored = [(self.cand(1), Evaluation(key="a", score=80, veto="pass", summary="strong", location="Austin")),
                  (self.cand(2), Evaluation(key="b", score=20, veto="pass")),
                  (self.cand(3), Evaluation(key="c", score=90, veto="fail", veto_reason="weapons maker")),
                  (self.cand(4), Evaluation(key="d", score=70, veto="pass", eligible=False,
                                            ineligible_reason="Requires PhD"))]
        outcomes, tally, reasons = [], {"vetoed": 0, "ineligible": 0, "below_threshold": 0, "found": 0}, Counter()
        _search_only(d, scored, outcomes, tally, reasons)
        self.assertEqual(sorted(o.status for o in outcomes), ["below_threshold", "dropped", "dropped", "found"])
        self.assertEqual(tally, {"vetoed": 1, "ineligible": 1, "below_threshold": 1, "found": 1})
        self.assertEqual(reasons, Counter({"Weapons or defense work": 1, "Requires MS/PhD": 1}))
        recs = fnd.load(d.settings.found)
        self.assertEqual([r["fit"] for r in recs.values()], [80])
        self.assertTrue(Seen(d.settings.seen).has(self.cand(1).key))
        self.assertFalse(d.settings.submit.exists())

    def test_dry_run_writes_nothing(self):
        d = self.deps(dry=True)
        _search_only(d, [(self.cand(1), Evaluation(key="a", score=80, veto="pass"))], [], {"found": 0}, Counter())
        self.assertFalse(d.settings.found.exists())
        self.assertFalse(Seen(d.settings.seen).has(self.cand(1).key))

    def test_run_all_uses_search_only_when_enabled(self):
        d = self.deps()
        ev = Evaluation(key="a", score=80, veto="pass", summary="strong")
        with mock.patch.object(paths, "SEARCH_ONLY", True), \
                mock.patch("autopilot.pipeline.evaluate_job", return_value=ev), \
                mock.patch("autopilot.pipeline._predraft", side_effect=AssertionError("drafted")), \
                mock.patch("autopilot.pipeline._process", side_effect=AssertionError("processed")):
            outcomes = run_all(d, [self.cand(1)], {"new": 1, "ats_boards": 5})
        self.assertEqual([o.status for o in outcomes], ["found"])
        stats = json.loads(fnd.stats_path(d.settings, "2026-11-22").read_text())
        self.assertEqual((stats["scanned"], stats["new"], stats["evaluated"], stats["found"]), (5, 1, 1, 1))

    def test_evaluation_search_only_fields_are_optional_and_sanitized(self):
        old = Evaluation.from_dict({"key": "k", "score": 50, "veto": "pass"})
        self.assertEqual((old.location, old.salary, old.work_mode, old.requirements), ("", "", "", []))
        ev = Evaluation.from_dict({"key": "k", "score": 50, "veto": "pass", "work_mode": "HYBRID\n",
                                   "requirements": ["a"] * 9, "salary": None, "location": "x" * 500})
        self.assertEqual((ev.work_mode, len(ev.requirements), ev.salary, len(ev.location)), ("hybrid", 5, "", 120))
        self.assertEqual(Evaluation.from_dict({"key": "k", "score": 1, "veto": "pass", "work_mode": "moon"}).work_mode, "")


if __name__ == "__main__":
    unittest.main()
