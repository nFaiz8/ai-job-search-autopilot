import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from autopilot import sweep as sw
from autopilot.denylist import DenyList
from autopilot.ledger import Seen, Tracker
from autopilot.scrape import scrape
from tests.autopilot.helpers import make_root
from tests.autopilot.test_scrape import fake_runner

GH_DATA = {"jobs": [
    {"id": 11, "title": "Electrical Engineering Intern", "company_name": "Atoms Inc",
     "location": {"name": "Austin, TX"}, "updated_at": "2026-11-01T10:00:00-05:00"},
    {"id": 12, "title": "Senior Engineer", "location": {"name": "Austin, TX"}}]}
LEVER_DATA = [{"id": "aaaaaaaa-0000-0000-0000-000000000001", "text": "Hardware Co-op", "createdAt": 1762000000000,
               "categories": {"location": "Boston, MA"}}, {"id": "x", "text": "Manager", "categories": {}}]
ASHBY_DATA = {"jobs": [{"id": "bbbbbbbb-0000-0000-0000-000000000002", "title": "Firmware Intern",
                        "location": "Remote - US", "publishedAt": "2026-10-30T00:00:00Z", "isListed": True},
                       {"id": "u", "title": "Unlisted Intern", "isListed": False}]}
WD_PAGE = {"total": 2, "jobPostings": [
    {"title": "RF Engineering Intern", "externalPath": "/job/US-CA-Santa-Clara/RF-Intern_JR100",
     "locationsText": "Santa Clara, CA"},
    {"title": "Director", "externalPath": "/job/US-CA/Director_JR1", "locationsText": "X"}]}
LISTS = {"greenhouse": ["atoms", "gone"], "lever": ["levco"], "ashby": ["ashco"],
         "workday": ["nv|wd5|NVSite", "wd5|wd5|junk", "bad tenant|wd1|x", "foo|wd1|FooSite"]}


def make_http(log=None, overrides=None):
    overrides = overrides or {}

    def http(method, url, body=None):
        if log is not None:
            log.append((method, url, body))
        for k, v in overrides.items():
            if k in url:
                return v() if callable(v) else v
        if url.startswith(sw.DATASET_BASE):
            return 200, LISTS[url.rsplit("/", 1)[1].split("_")[0]]
        if "boards-api.greenhouse.io" in url:
            return (404, None) if "/gone/" in url else (200, GH_DATA)
        if "api.lever.co" in url:
            return 200, LEVER_DATA
        if "api.ashbyhq.com" in url:
            return 200, ASHBY_DATA
        if "/wday/cxs/" in url:
            return (200, WD_PAGE) if "/nv/" in url else (404, None)
        return 0, None
    return http


class ParserTests(unittest.TestCase):
    def test_greenhouse(self):
        (r,) = sw.parse_greenhouse("atoms", GH_DATA)
        self.assertEqual((r["company"], r["location"], r["date"], r["source"]),
                         ("Atoms Inc", "Austin, TX", "2026-11-01", "sweep"))
        self.assertEqual(r["url"], "https://job-boards.greenhouse.io/atoms/jobs/11")
        self.assertEqual(r["source_id"], "greenhouse:atoms:11")

    def test_lever(self):
        (r,) = sw.parse_lever("levco", LEVER_DATA)
        self.assertEqual((r["title"], r["location"], r["company"]), ("Hardware Co-op", "Boston, MA", "levco"))
        self.assertEqual(r["url"], "https://jobs.lever.co/levco/aaaaaaaa-0000-0000-0000-000000000001")
        self.assertRegex(r["date"], r"^2025-1")

    def test_ashby_skips_unlisted(self):
        (r,) = sw.parse_ashby("ashco", ASHBY_DATA)
        self.assertEqual(r["url"], "https://jobs.ashbyhq.com/ashco/bbbbbbbb-0000-0000-0000-000000000002")
        self.assertEqual(r["date"], "2026-10-30")

    def test_workday_url_is_public_form_the_adapter_accepts(self):
        from autopilot.ats import detect_ats, posting_id
        (r,) = sw.parse_workday("nv", "wd5", "NVSite", WD_PAGE)
        self.assertEqual(r["url"], "https://nv.wd5.myworkdayjobs.com/NVSite/job/US-CA-Santa-Clara/RF-Intern_JR100")
        self.assertEqual(detect_ats(r["url"]), "workday")
        self.assertEqual(posting_id(r["url"]), "workday.nv.jr100")

    def test_intern_regex(self):
        for t in ("Summer Intern", "Engineering Internship", "Co-op Engineer", "Coop"):
            self.assertTrue(sw.INTERN_RE.search(t), t)
        for t in ("International Sales", "Internal Tools Engineer", "Engineer"):
            self.assertFalse(sw.INTERN_RE.search(t), t)

    def test_garbage_payloads(self):
        self.assertEqual(sw.parse_greenhouse("x", None), [])
        self.assertEqual(sw.parse_lever("x", {}), [])
        self.assertEqual(sw.parse_workday("a", "wd1", "s", [1]), [])

    def test_us_location(self):
        for t in ("Austin, TX", "Remote - US", "California", "United States", "New York"):
            self.assertTrue(sw.is_us_location(t), t)
        for t in ("London, UK", "Tbilisi, Georgia", "Berlin", "", None):
            self.assertFalse(sw.is_us_location(t), t)

    def test_foreign_names_beat_weak_us_evidence(self):
        for t in ("Remote, Netherlands", "Bangalore, IN", "Berlin, DE", "Hyderabad, IN", "Toronto, ON", "Remote - Canada"):
            self.assertFalse(sw.is_us_location(t), t)
        for t in ("Remote - US or Canada", "New Mexico", "Santa Clara, California, United States", "Remote, NJ"):
            self.assertTrue(sw.is_us_location(t), t)


class ListTests(unittest.TestCase):
    def test_junk_workday_tenants_dropped(self):
        got = sw.workday_entries(LISTS["workday"])
        self.assertEqual(got, [("nv", "wd5", "NVSite"), ("foo", "wd1", "FooSite")])

    def test_list_cached_24h(self):
        d = Path(tempfile.mkdtemp())
        log = []
        http = make_http(log)
        sw.load_list("lever", d, http, now=lambda: __import__("time").time())
        sw.load_list("lever", d, http)
        self.assertEqual(len(log), 1)
        f = d / "sweep-lever.json"
        old = f.stat().st_mtime - 25 * 3600
        import os
        os.utime(f, (old, old))
        sw.load_list("lever", d, http)
        self.assertEqual(len(log), 2)

    def test_stale_cache_used_when_download_fails(self):
        d = Path(tempfile.mkdtemp())
        (d / "sweep-lever.json").write_text('["old"]')
        import os
        os.utime(d / "sweep-lever.json", (1, 1))
        self.assertEqual(sw.load_list("lever", d, lambda *a: (0, None)), ["old"])


class RetryTests(unittest.TestCase):
    def test_retries_only_429_and_5xx(self):
        sleeps, calls = [], []

        def http(m, u, b=None):
            calls.append(1)
            return (429, None) if len(calls) < 3 else (200, {"ok": 1})
        self.assertEqual(sw._request(http, sleeps.append, "GET", "u"), (200, {"ok": 1}))
        self.assertEqual(len(sleeps), 2)
        calls.clear()
        self.assertEqual(sw._request(lambda *a: (calls.append(1), (404, None))[1], sleeps.append, "GET", "u")[0], 404)
        self.assertEqual(len(calls), 1)


class Retry429Tests(unittest.TestCase):
    def seq(self, results):
        it, calls = iter(results), []

        def http(m, u, b=None):
            calls.append(1)
            return next(it)
        return http, calls

    def test_retry_after_honored_clamped_and_min_one(self):
        http, _ = self.seq([(429, {"retry_after": 7}), (429, {"retry_after": 600}), (429, {"retry_after": 0}),
                            (200, {"ok": 1})])
        sleeps = []
        self.assertEqual(sw._request(http, sleeps.append, "GET", "u"), (200, {"ok": 1}))
        self.assertEqual(sleeps, [7.0, float(sw.MAX_WAIT_429), 1.0])

    def test_no_header_falls_back_to_exponential_backoff(self):
        http, _ = self.seq([(429, None), (429, None), (200, {})])
        sleeps = []
        sw._request(http, sleeps.append, "GET", "u")
        self.assertEqual(sleeps, [max(1.0, sw.BACKOFF_S), sw.BACKOFF_S * 2])

    def test_gives_up_after_retries_429(self):
        http, calls = self.seq([(429, None)] * 20)
        sleeps = []
        self.assertEqual(sw._request(http, sleeps.append, "GET", "u")[0], 429)
        self.assertEqual(len(calls), sw.RETRIES_429 + 1)
        self.assertEqual(len(sleeps), sw.RETRIES_429)

    def test_5xx_still_only_retries_twice(self):
        http, calls = self.seq([(503, None)] * 20)
        sw._request(http, lambda s: None, "GET", "u")
        self.assertEqual(len(calls), sw.RETRIES + 1)

    def test_never_sleeps_past_the_budget(self):
        http, calls = self.seq([(429, {"retry_after": 30})] * 20)
        sleeps = []
        status, _ = sw._request(http, sleeps.append, "GET", "u", remaining=lambda: 10)
        self.assertEqual((status, sleeps, len(calls)), (429, [], 1))
        http, calls = self.seq([(429, {"retry_after": 5}), (429, {"retry_after": 5}), (200, {})])
        left = [12.0]

        def sleep(w):
            sleeps.append(w)
            left[0] -= w
        status, _ = sw._request(http, sleep, "GET", "u", remaining=lambda: left[0])
        self.assertEqual((status, sleeps), (200, [5.0, 5.0]))

    def test_urllib_http_parses_retry_after_header(self):
        import email.message
        import urllib.error
        hdrs = email.message.Message()
        hdrs["Retry-After"] = "12"
        err = urllib.error.HTTPError("u", 429, "Too Many", hdrs, None)
        with mock.patch("urllib.request.urlopen", side_effect=err):
            self.assertEqual(sw.urllib_http("GET", "https://x.test/"), (429, {"retry_after": 12.0}))
        hdrs.replace_header("Retry-After", "Wed, 21 Oct 2026 07:28:00 GMT")
        with mock.patch("urllib.request.urlopen", side_effect=err):
            self.assertEqual(sw.urllib_http("GET", "https://x.test/"), (429, None))

    def test_same_tenant_never_fetched_concurrently(self):
        import threading
        import time
        active, peak, lock = {}, [0], threading.Lock()

        def http(m, u, b=None):
            host = u.split("/")[2]
            with lock:
                active[host] = active.get(host, 0) + 1
                peak[0] = max(peak[0], active[host])
            time.sleep(0.01)
            with lock:
                active[host] -= 1
            return 200, {"total": 0, "jobPostings": []}
        lists = {"greenhouse": [], "lever": [], "ashby": [],
                 "workday": [f"acme|wd5|Site{i}" for i in range(8)] + ["other|wd1|S"]}

        def fake(m, u, b=None):
            if u.startswith(sw.DATASET_BASE):
                return 200, lists[u.rsplit("/", 1)[1].split("_")[0]]
            return http(m, u, b)
        sw.sweep(Path(tempfile.mkdtemp()), http=fake, sleep=lambda s: None)
        self.assertEqual(peak[0], 1)


class SweepTests(unittest.TestCase):
    def setUp(self):
        self.d = Path(tempfile.mkdtemp())

    def run_sweep(self, http=None, **kw):
        return sw.sweep(self.d, http=http or make_http(), sleep=lambda s: None, **kw)

    def test_full_run_counts_and_rows(self):
        rows, info = self.run_sweep()
        self.assertEqual({r["source_id"] for r in rows}, {
            "greenhouse:atoms:11", "lever:levco:aaaaaaaa-0000-0000-0000-000000000001",
            "ashby:ashco:bbbbbbbb-0000-0000-0000-000000000002", "workday:nv:JR100"})
        self.assertEqual(info["greenhouse"]["ok"], 1)
        self.assertEqual(info["greenhouse"]["dead"], 1)
        self.assertEqual(info["workday"]["attempted"], 2)      # junk tenants never attempted
        self.assertEqual(info["workday"]["dead"], 1)
        self.assertFalse(info["timed_out"])

    def test_workday_request_shape_and_paging(self):
        log = []
        pages = [{"total": 25, "jobPostings": [{"title": "A Intern", "externalPath": "/job/x/A_JR1"}] * 20},
                 {"total": 25, "jobPostings": [{"title": "B Intern", "externalPath": "/job/x/B_JR2"}] * 5}]
        calls = iter(pages)
        http = make_http(log, {"/wday/cxs/nv/": lambda: (200, next(calls))})
        rows, _ = self.run_sweep(http)
        posts = [b for m, u, b in log if m == "POST" and "/nv/" in u]
        self.assertEqual([b["offset"] for b in posts], [0, 20])
        self.assertEqual(posts[0], {"appliedFacets": {}, "limit": 20, "offset": 0, "searchText": "intern"})
        self.assertEqual({r["source_id"] for r in rows if r["source_id"].startswith("workday:nv")},
                         {"workday:nv:JR1", "workday:nv:JR2"})

    def test_dead_boards_remembered_for_7_days(self):
        log = []
        self.run_sweep(make_http(log))
        self.assertIn("greenhouse|gone", json.loads((self.d / "sweep-dead-boards.json").read_text()))
        log.clear()
        _, info = self.run_sweep(make_http(log))
        self.assertFalse([1 for m, u, b in log if "/gone/" in u])
        self.assertEqual(info["greenhouse"]["skipped_dead"], 1)
        log.clear()
        _, info = self.run_sweep(make_http(log), now=lambda: __import__("time").time() + 8 * 86400)
        self.assertTrue([1 for m, u, b in log if "/gone/" in u])

    def test_non_404_failure_is_not_dead(self):
        http = make_http(overrides={"/gone/": (500, None)})
        self.run_sweep(http)
        self.assertNotIn("greenhouse|gone", json.loads((self.d / "sweep-dead-boards.json").read_text()))

    def test_time_budget_returns_partial(self):
        _, info = self.run_sweep(budget_s=0)
        self.assertTrue(info["timed_out"])
        rows, _ = sw.sweep(Path(tempfile.mkdtemp()), budget_s=0, http=make_http(), sleep=lambda s: None)
        self.assertEqual(rows, [])

    def test_budget_expires_mid_run(self):
        n = {"i": 0}

        def mono():
            n["i"] += 1
            return 0 if n["i"] < 8 else 10_000
        rows, info = sw.sweep(Path(tempfile.mkdtemp()), budget_s=100, http=make_http(), sleep=lambda s: None,
                              monotonic=mono)
        self.assertTrue(info["timed_out"])


class ScrapeMergeTests(unittest.TestCase):
    def test_sweep_is_third_source_and_loses_ties(self):
        tmp = Path(tempfile.mkdtemp())
        s = make_root(tmp, deny=[{"name": "Rocket Lab", "aliases": [], "reason": "x"}])
        gh = {"id": "greenhouse:atoms:11", "title": "Electrical Engineering Intern", "company": "Atoms Inc",
              "location": "Austin, TX", "date": "2026-11-01", "url": "https://job-boards.greenhouse.io/atoms/jobs/11"}
        swp = [
            {"company": "atoms", "title": "Electrical Engineering Intern", "location": "Austin, TX",
             "url": "https://job-boards.greenhouse.io/atoms/jobs/11", "source": "sweep",
             "source_id": "greenhouse:atoms:11", "date": None},
            {"company": "newco", "title": "Hardware Engineering Intern", "location": "Boston, MA",
             "url": "https://jobs.lever.co/newco/aaaaaaaa-0000-0000-0000-000000000009", "source": "sweep",
             "source_id": "lever:newco:aaaaaaaa-0000-0000-0000-000000000009", "date": None},
            {"company": "rocketlab", "title": "EE Intern", "location": "Long Beach, CA",
             "url": "https://jobs.lever.co/rocketlab/aaaaaaaa-0000-0000-0000-000000000008", "source": "sweep",
             "source_id": "lever:rocketlab:x", "date": None},
            {"company": "ukco", "title": "Electrical Intern", "location": "London, UK",
             "url": "https://jobs.lever.co/ukco/aaaaaaaa-0000-0000-0000-000000000007", "source": "sweep",
             "source_id": "lever:ukco:x", "date": None},
            {"company": "swco", "title": "Software Intern", "location": "Austin, TX",
             "url": "https://jobs.lever.co/swco/aaaaaaaa-0000-0000-0000-000000000006", "source": "sweep",
             "source_id": "lever:swco:x", "date": None}]
        with mock.patch("autopilot.scrape.SWEEP", True), mock.patch("autopilot.sweep.sweep", return_value=(swp, {})):
            seen = Seen(s.seen)
            cands, stats = scrape(s, fake_runner([], [gh]), Tracker(s.tracker), seen, DenyList.load(s))
        by = {c.company: c for c in cands}
        self.assertEqual(by["Atoms Inc"].source, "ats-boards")
        self.assertEqual(by["newco"].source, "sweep")
        self.assertEqual(set(by), {"Atoms Inc", "newco"})       # rocketlab denied, UK dropped, software off-target
        self.assertEqual(stats["sweep"], 4)                      # the UK row was dropped before counting
        self.assertEqual(stats["denied"], 1)
        self.assertEqual(stats["off_target"], 1)

    def test_sweep_crash_does_not_break_scrape(self):
        tmp = Path(tempfile.mkdtemp())
        s = make_root(tmp)
        with mock.patch("autopilot.scrape.SWEEP", True), mock.patch("autopilot.sweep.sweep", side_effect=OSError):
            cands, stats = scrape(s, fake_runner([], []), Tracker(s.tracker), Seen(s.seen), DenyList.load(s))
        self.assertEqual((cands, stats["sweep"]), ([], 0))


if __name__ == "__main__":
    unittest.main()
