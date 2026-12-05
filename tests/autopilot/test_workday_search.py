import json
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

from autopilot import workday_search as w
from autopilot.posting import fetch_posting
from tests.autopilot.helpers import make_root

CO = {"name": "Acme Electronics", "url": "https://acme.wd5.myworkdayjobs.com/en-US/AcmeCareers", "tenant": "acme",
      "site": "AcmeCareers", "category": "semis", "total": 0}
CO = {**CO, "host": "acme.wd5.myworkdayjobs.com"}


def post(n, title=None, loc="Princeton, NJ", posted="Posted Today"):
    return {"title": title or f"Test Engineer Intern {n}", "externalPath": f"/job/Princeton-NJ/Test-Engineer-Intern_R{n}",
            "locationsText": loc, "postedOn": posted, "bulletFields": [f"R{n}"]}


class FakeSite:
    """Records calls; `corpus` maps searchText -> list of postings. total is reported on the first page only."""
    def __init__(self, corpus, fail_on=None):
        self.corpus, self.calls, self.fail_on = corpus, [], fail_on

    def __call__(self, method, url, body=None):
        self.calls.append((method, url, body))
        if self.fail_on and self.fail_on in url:
            raise RuntimeError("boom")
        rows = self.corpus.get(body["searchText"], [])
        off = body["offset"]
        return {"total": len(rows) if off == 0 else 0, "jobPostings": rows[off:off + body["limit"]]}


class SearchSiteTests(unittest.TestCase):
    def test_pagination_uses_first_page_total_only(self):
        rows = [post(i) for i in range(45)]
        http = FakeSite({"": rows, "firmware": rows})
        out = w.search_site(CO, http, ["firmware"], small_site_shortcut=False)
        self.assertEqual(len(out), 45)
        kw_calls = [c for c in http.calls if c[2]["searchText"] == "firmware"]
        self.assertEqual([c[2]["offset"] for c in kw_calls], [0, 20, 40])
        self.assertTrue(all(c[1] == "https://acme.wd5.myworkdayjobs.com/wday/cxs/acme/AcmeCareers/jobs"
                            for c in http.calls))

    def test_keywords_dedupe_by_external_path(self):
        a, b = [post(1), post(2)], [post(2), post(3)]
        out = w.search_site(CO, FakeSite({"": [post(i) for i in range(400)], "x": a, "y": b}), ["x", "y"])
        self.assertEqual(sorted(p["externalPath"] for p in out), sorted({p["externalPath"] for p in a + b}))

    def test_small_site_lists_everything_once_without_keywords(self):
        rows = [post(i) for i in range(30)]
        http = FakeSite({"": rows})
        out = w.search_site(CO, http)
        self.assertEqual(len(out), 30)
        self.assertTrue(all(c[2]["searchText"] == "" for c in http.calls))

    def test_large_site_uses_keywords(self):
        http = FakeSite({"": [post(i) for i in range(301)], "intern": [post(1)]})
        w.search_site(CO, http, ["intern"])
        self.assertIn("intern", {c[2]["searchText"] for c in http.calls})

    def test_per_keyword_cap(self):
        rows = [post(i) for i in range(900)]
        http = FakeSite({"": rows, "k": rows})
        out = w.search_site(CO, http, ["k"], small_site_shortcut=False)
        self.assertEqual(len(out), 500)

    def test_stops_on_empty_page(self):
        http = mock.Mock(side_effect=[{"total": 100, "jobPostings": [post(1)]}, {"total": 0, "jobPostings": []}])
        sink: dict = {}
        w._query(CO, http, "k", 500, None, sink)
        self.assertEqual(len(sink), 1)
        self.assertEqual(http.call_count, 2)

    def test_failing_site_is_skipped_and_counted(self):
        bad = {**CO, "name": "Bad", "tenant": "bad", "site": "B", "host": "bad.wd1.myworkdayjobs.com"}
        http = FakeSite({"": [post(1), post(2)]}, fail_on="/cxs/bad/")
        cands, stats = w.search_all([CO, bad], http)
        self.assertEqual(stats, {"workday": 2, "workday_sites_failed": 1, "workday_sites_partial": 0})
        self.assertEqual({c.company for c in cands}, {"Acme Electronics"})

    def test_site_failing_midway_keeps_earlier_keywords(self):
        big = [post(i) for i in range(400)]

        class Flaky(FakeSite):
            def __call__(self, method, url, body=None):
                if body["searchText"] == "y":
                    raise RuntimeError("429")
                return super().__call__(method, url, body)
        http = Flaky({"": big, "x": [post(1), post(2)]})
        cands, stats = w.search_all([CO], http, keywords=["x", "y", "z"])
        self.assertEqual(len(cands), 2)
        self.assertEqual((stats["workday_sites_failed"], stats["workday_sites_partial"]), (0, 1))
        self.assertFalse(any(c[2]["searchText"] == "z" for c in http.calls))


class DefaultHttpTests(unittest.TestCase):
    def _err(self, code, retry_after=None):
        import urllib.error
        from email.message import Message
        h = Message()
        if retry_after is not None:
            h["Retry-After"] = retry_after
        return urllib.error.HTTPError("https://x", code, "err", h, None)

    def test_429_waits_retry_after_then_succeeds(self):
        import io
        ok = mock.MagicMock()
        ok.__enter__.return_value = io.BytesIO(b'{"total": 1}')
        with mock.patch.object(w.urllib.request, "urlopen", side_effect=[self._err(429, "7"), ok]), \
                mock.patch.object(w.time, "sleep") as sleep:
            self.assertEqual(w.default_http("GET", "https://x"), {"total": 1})
        self.assertIn(mock.call(7.0), sleep.call_args_list)

    def test_429_gives_up_after_retries(self):
        errs = [self._err(429) for _ in range(w.RETRIES_429 + 1)]
        with mock.patch.object(w.urllib.request, "urlopen", side_effect=errs), mock.patch.object(w.time, "sleep"):
            with self.assertRaises(w.urllib.error.HTTPError):
                w.default_http("GET", "https://x")

    def test_404_is_not_retried(self):
        with mock.patch.object(w.urllib.request, "urlopen", side_effect=[self._err(404)]) as op, \
                mock.patch.object(w.time, "sleep"):
            with self.assertRaises(w.urllib.error.HTTPError):
                w.default_http("GET", "https://x")
        self.assertEqual(op.call_count, 1)


class ConfigTests(unittest.TestCase):
    def test_parse_url_with_and_without_locale(self):
        self.assertEqual(w.parse_url("https://jj.wd5.myworkdayjobs.com/JJ"), ("jj.wd5.myworkdayjobs.com", "JJ"))
        self.assertEqual(w.parse_url("https://jj.wd5.myworkdayjobs.com/en-US/JJ/"), ("jj.wd5.myworkdayjobs.com", "JJ"))
        with self.assertRaises(ValueError):
            w.parse_url("https://jj.wd5.myworkdayjobs.com/")

    def test_load_companies_skips_bad_entries_and_missing_file(self):
        d = Path(tempfile.mkdtemp())
        self.assertEqual(w.load_companies(d / "none.json"), [])
        (d / "c.json").write_text(json.dumps([{"name": "A", "url": "https://a.wd1.myworkdayjobs.com/A"},
                                              {"name": "B", "url": "nonsense"}]))
        out = w.load_companies(d / "c.json")
        self.assertEqual([(c["name"], c["tenant"], c["site"]) for c in out], [("A", "a", "A")])

    def test_shipped_config_loads(self):
        from autopilot.paths import Settings
        # shipped empty: the curated source does nothing until sites are added
        self.assertEqual(w.load_companies(Settings.default().workday_companies), [])
        self.assertEqual(w.load_companies(Path(tempfile.mkdtemp()) / "missing.json"), [])


class CandidateTests(unittest.TestCase):
    def test_fields(self):
        c = w.to_candidate(CO, post(9, loc="3 Locations", posted="Posted 3 Days Ago"), today=date(2026, 11, 22))
        self.assertEqual(c.source, "workday")
        self.assertEqual(c.source_id, "workday:acme:AcmeCareers:/job/Princeton-NJ/Test-Engineer-Intern_R9")
        self.assertEqual(c.url, "https://acme.wd5.myworkdayjobs.com/en-US/AcmeCareers/job/Princeton-NJ/Test-Engineer-Intern_R9")
        self.assertEqual((c.company, c.location, c.date), ("Acme Electronics", "3 Locations", "2026-11-19"))

    def test_posted_dates(self):
        t = date(2026, 11, 22)
        f = lambda s: w._posted_date(s, t)  # noqa: E731
        self.assertEqual(f("Posted Today"), "2026-11-22")
        self.assertEqual(f("Posted Yesterday"), "2026-11-21")
        self.assertEqual(f("Posted 30+ Days Ago"), "2026-10-23")
        self.assertEqual(f(""), "")
        self.assertEqual(f("Posted sometime"), "")

    def test_posting_id_dedupe_key_exists(self):
        from autopilot.ats import posting_id
        c = w.to_candidate(CO, post(9))
        self.assertEqual(posting_id(c.url), "workday.acme.r9")


class DetailTests(unittest.TestCase):
    def test_html_to_text(self):
        t = w.html_to_text("<p>Hello &amp; welcome</p><ul><li>Run tests</li><li>Probe boards</li></ul>"
                           "<script>x()</script>Line<br/>two&nbsp;end")
        self.assertEqual(t, "Hello & welcome\n\n- Run tests\n- Probe boards\nLine\ntwo end")

    def test_fetch_detail(self):
        calls = []

        def http(method, url, body=None):
            calls.append((method, url))
            return {"jobPostingInfo": {"title": "EE Intern", "jobDescription": "<p>Do <b>engineering</b></p>",
                                       "location": "Princeton, NJ", "additionalLocations": ["Raritan, NJ"],
                                       "timeType": "Full time", "jobReqId": "R9", "externalUrl": "https://x/y"},
                    "hiringOrganization": {"name": "6267-Acme Legal Entity"}}
        sid = "workday:acme:AcmeCareers:/job/Princeton-NJ/Test-Engineer-Intern_R9"
        out = w.fetch_detail(sid, http, [CO])
        self.assertEqual(calls, [("GET", "https://acme.wd5.myworkdayjobs.com/wday/cxs/acme/AcmeCareers"
                                         "/job/Princeton-NJ/Test-Engineer-Intern_R9")])
        self.assertTrue(out.startswith("EE Intern\nAcme Electronics\nPrinceton, NJ; Raritan, NJ\nTime type: Full time\n"
                                       "Req ID: R9\nhttps://x/y\n\n"))
        self.assertTrue(out.endswith("Do engineering"))

    def test_fetch_detail_rejects_bad_ids_and_unknown_sites(self):
        with self.assertRaises(ValueError):
            w.fetch_detail("workday:acme:AcmeCareers:/../x", lambda *a: {}, [CO])
        with self.assertRaises(RuntimeError):
            w.fetch_detail("workday:zzz:Z:/job/a_R1", lambda *a: {}, [CO])

    def test_fetch_posting_dispatches_workday(self):
        s = make_root(Path(tempfile.mkdtemp()))
        s.workday_companies.write_text(json.dumps([{"name": "Acme", "url": CO["url"], "tenant": "acme",
                                                    "site": "AcmeCareers"}]))
        cand = w.to_candidate(CO, post(9))
        with mock.patch.object(w, "default_http", return_value={"jobPostingInfo": {"title": "T",
                               "jobDescription": "<p>d</p>"}}):
            out = fetch_posting(s, cand, runner=None)
        self.assertIn("T", out)
        self.assertTrue(out.endswith("d"))


if __name__ == "__main__":
    unittest.main()

