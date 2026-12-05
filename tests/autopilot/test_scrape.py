import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock

from autopilot.denylist import DenyList
from autopilot.ledger import Seen, Tracker
from autopilot.paths import Settings
from autopilot.scrape import bun_runner, scrape
from tests.autopilot.helpers import make_root


def fake_runner(simplify_rows, ats_rows):
    def run(args):
        rows = simplify_rows if "simplify" in args[0] else ats_rows
        page = int(args[args.index("--page") + 1]) if "--page" in args else 1
        out = rows if page == 1 else []
        return json.dumps({"meta": {"count": len(out), "totalMatches": len(rows)}, "results": out})
    return run


GH = {"id": "greenhouse:atoms:111", "title": "Electrical Engineering Intern", "company": "Atoms",
      "location": "San Francisco, CA", "date": "2026-10-12", "url": "https://job-boards.greenhouse.io/atoms/jobs/111"}
SIMPLIFY_SAME = {"id": "uuid-1", "title": "Electrical Engineering Intern - Summer 2027", "company": "Atoms",
                 "location": "SF, CA", "date": "2026-10-12",
                 "url": "https://job-boards.greenhouse.io/atoms/jobs/111?gh_src=simplify"}
WORKDAY = {"id": "uuid-2", "title": "Hardware Engineering Intern", "company": "NVIDIA", "location": "Santa Clara, CA",
           "date": "2026-10-13", "url": "https://nvidia.wd5.myworkdayjobs.com/NVIDIAExternalCareerSite/job/x_JR1"}
ROCKET = {"id": "uuid-3", "title": "EE Intern", "company": "Rocket Lab USA", "location": "Long Beach, CA",
          "date": "2026-10-13", "url": "https://job-boards.greenhouse.io/rocketlab/jobs/7990683003"}
RTX = {"id": "uuid-4", "title": "EE Intern", "company": "RTX Corporation", "location": "McKinney, TX",
       "date": "2026-10-13", "url": "https://globalhr.wd5.myworkdayjobs.com/x"}


class ScrapeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.s = make_root(self.tmp, deny=[{"name": "Rocket Lab", "aliases": [], "reason": "nat-sec space"}])
        p = mock.patch("autopilot.scrape.SWEEP", False)   # the sweep has its own tests; never touch the network here
        p.start()
        self.addCleanup(p.stop)

    def run_scrape(self, simplify, ats, tracker_rows=""):
        if tracker_rows:
            self.s.tracker.write_text(self.s.tracker.read_text() + tracker_rows)
        seen = Seen(self.s.seen)
        cands, stats = scrape(self.s, fake_runner(simplify, ats), Tracker(self.s.tracker), seen,
                              DenyList.load(self.s))
        return cands, stats, seen

    def test_cross_source_duplicate_collapses(self):
        cands, stats, _ = self.run_scrape([SIMPLIFY_SAME, WORKDAY], [GH])
        self.assertEqual(len(cands), 2)
        atoms = [c for c in cands if c.company == "Atoms"][0]
        self.assertEqual(atoms.source, "ats-boards")          # the richer source wins
        self.assertEqual(atoms.source_id, "greenhouse:atoms:111")

    def test_tracker_source_url_dedupes(self):
        row = ("2026-10-10,Atoms,Robotics,\"Electrical Engineering Intern, Summer 2027\",internship,online,applied,,86,"
               "x,,,https://job-boards.greenhouse.io/atoms/jobs/111,\n")
        cands, stats, _ = self.run_scrape([SIMPLIFY_SAME], [GH], tracker_rows=row)
        self.assertEqual(cands, [])
        self.assertEqual(stats["known"], 1)

    def test_same_posting_two_hosts_and_titles_collapses(self):
        uuid = "0b4c1f2e-1a2b-4c3d-9e8f-001122334455"
        a = {"id": "lever:acme:" + uuid, "title": "EE Intern", "company": "Acme", "location": "NY",
             "url": f"https://jobs.lever.co/acme/{uuid}"}
        b = {"id": "u9", "title": "EE Intern - Summer 2027", "company": "Acme", "location": "NY",
             "url": f"https://jobs.lever.co/acme/{uuid}/apply?lever-source=Simplify"}
        gh = {"id": "u10", "title": "Electrical Engineering Intern (Summer 2027)", "company": "Atoms",
              "location": "SF", "url": "https://boards.greenhouse.io/atoms/jobs/111"}
        cands, _, _ = self.run_scrape([b, gh], [a, GH])
        self.assertEqual(sorted(c.url for c in cands),
                         sorted([f"https://jobs.lever.co/acme/{uuid}", GH["url"]]))

    def test_company_page_wrapping_a_greenhouse_board_is_the_same_posting(self):
        # Zipline (2026-10-15): one job on zipline.com?gh_jid= and on its board, under two titles; both got drafted.
        site = {"id": "u11", "title": "Firmware Engineer Intern", "company": "Atoms", "location": "SF",
                "url": "https://www.atoms.com/open-roles/111?gh_jid=111"}
        board = dict(SIMPLIFY_SAME, title="Firmware Engineer Intern (Summer 2027)")
        cands, _, _ = self.run_scrape([site, board], [])
        self.assertEqual([c.url for c in cands], [board["url"]])          # the submittable form wins
        row = ("2026-10-10,Atoms,Robotics,Firmware Engineer Intern,internship,online,applied,,86,"
               "x,,,https://www.atoms.com/open-roles/111?gh_jid=111,\n")
        cands, stats, _ = self.run_scrape([], [GH], tracker_rows=row)
        self.assertEqual(cands, [])
        self.assertEqual(stats["known"], 1)

    def test_tracker_row_with_other_url_form_dedupes(self):
        row = ("2026-10-10,Atoms,Robotics,EE Intern (hand entered),internship,online,applied,,86,"
               "x,,,https://boards.greenhouse.io/atoms/jobs/111,\n")
        cands, stats, _ = self.run_scrape([], [GH], tracker_rows=row)
        self.assertEqual(cands, [])
        self.assertEqual(stats["known"], 1)

    def test_seen_posting_under_other_key_is_skipped_unless_retryable(self):
        seen = Seen(self.s.seen)
        seen.add("atoms_old-title", outcome="below_threshold", url="https://boards.greenhouse.io/atoms/jobs/111")
        seen.save()
        cands, _, _ = self.run_scrape([], [GH])
        self.assertEqual(cands, [])
        seen = Seen(self.s.seen)
        seen.add("atoms_old-title", outcome="error", attempts=1, url="https://boards.greenhouse.io/atoms/jobs/111")
        seen.save()
        cands, _, _ = self.run_scrape([], [GH])
        self.assertEqual(len(cands), 1)

    def test_deny_alias_and_suffix(self):
        cands, stats, seen = self.run_scrape([ROCKET, RTX, WORKDAY], [])
        self.assertEqual([c.company for c in cands], ["NVIDIA"])
        self.assertEqual(stats["denied"], 2)
        self.assertTrue(any(v.get("outcome") == "denied" for v in seen.data.values()))

    def test_seen_jobs_skipped(self):
        _, _, seen = self.run_scrape([WORKDAY], [])
        seen.add("nvidia_hardware-engineering-intern", outcome="below_threshold")
        seen.save()
        cands, _, _ = self.run_scrape([WORKDAY], [])
        self.assertEqual(cands, [])

    def test_canonical_url_from_ats_id(self):
        row = dict(GH, url="https://example.com/redirect")
        cands, _, _ = self.run_scrape([], [row])
        self.assertEqual(cands[0].url, "https://job-boards.greenhouse.io/atoms/jobs/111")


class DenyListTests(unittest.TestCase):
    def test_parses_eval_framework_names(self):
        s = make_root(Path(tempfile.mkdtemp()))
        d = DenyList.load(s)
        for name in ["Anduril Industries", "Lockheed Martin Space", "Raytheon", "RTX", "BAE Systems Inc."]:
            self.assertTrue(d.is_denied(name), name)
        for name in ["Atoms", "Mill", "Lockheedish Robotics"]:
            self.assertFalse(d.is_denied(name), name)


class BunRunnerTests(unittest.TestCase):
    @unittest.skipIf(sys.platform == "win32", "the fake bun is a shell script")
    def test_returns_output_larger_than_a_pipe_buffer(self):
        tmp = Path(tempfile.mkdtemp())
        fake = tmp / "bun"
        fake.write_text("#!/bin/sh\nhead -c 200000 /dev/zero | tr '\\0' 'a'\n")
        fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
        with mock.patch.dict(os.environ, {"PATH": f"{tmp}{os.pathsep}{os.environ['PATH']}"}):
            out = bun_runner(tmp)(["search"])
        self.assertEqual(len(out), 200000)


class RealDenyListTests(unittest.TestCase):
    def test_real_files_veto_defense_names(self):
        d = DenyList.load(Settings.default())
        for name in ["RTX Corporation", "L3Harris Technologies, Inc.", "Northrop Grumman Corp.", "Lockheed Martin"]:
            self.assertTrue(d.is_denied(name), name)
        for name in ["Atoms", "Mill"]:
            self.assertFalse(d.is_denied(name), name)

    def test_eval_framework_names_parse_without_deny_json(self):
        tmp = Path(tempfile.mkdtemp())
        empty = tmp / "deny.json"
        empty.write_text(json.dumps({"companies": []}), encoding="utf-8")
        s = replace(Settings.default(), deny_simplify=empty)
        d = DenyList.load(s)
        self.assertTrue(d.names)
        self.assertTrue({"raytheon", "rtx"} & d.names, sorted(d.names))


class BunRunnerErrorTests(unittest.TestCase):
    def test_nonzero_exit_raises_with_args_and_stderr_tail(self):
        err = b"x" * 3000 + b"TAIL-MARKER"
        failure = subprocess.CalledProcessError(2, ["bun"], stderr=err)
        with mock.patch("autopilot.scrape.subprocess.run", side_effect=failure):
            with self.assertRaises(RuntimeError) as ctx:
                bun_runner(Path(tempfile.mkdtemp()))(["search", "--intern"])
        msg = str(ctx.exception)
        self.assertIn("search --intern", msg)
        self.assertIn("TAIL-MARKER", msg)
        self.assertNotIn("x" * 2001, msg)
        self.assertIs(ctx.exception.__cause__, failure)


class RelevanceTests(unittest.TestCase):
    def test_core_loose_and_off_target_titles(self):
        from autopilot.scrape import relevance
        for t in ["Electrical Engineering Intern", "Embedded Software Engineer Intern", "Avionics Intern", "RF Hardware Intern"]:
            self.assertEqual(relevance(t), 0, t)
        for t in ["Mechanical Engineering Intern", "Manufacturing Engineering Intern (Summer 2027)", "Intern, Engineering"]:
            self.assertEqual(relevance(t), 1, t)
        self.assertEqual(relevance("Build Team Intern", "Hardware Engineering"), 1)
        for t in ["Software Engineer Intern", "Data Science Intern", "UI/UX Design Intern", "Product Management Intern",
                  "Build Team Intern", "Hardware Engineer, New Grad", "Civil Engineering Intern"]:
            self.assertIsNone(relevance(t), t)
