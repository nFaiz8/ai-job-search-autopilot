import tempfile
import unittest
import urllib.error
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

from autopilot import usajobs_search as u
from autopilot.posting import fetch_posting
from autopilot.source_cache import SourceCache
from tests.autopilot.helpers import make_root

CREDS = ("secret-key", "me@example.com")


def item(oid, title="Electronics Engineer", grade="GS", low="05", locs=("Washington, District of Columbia",),
         org="Naval Research Laboratory"):
    return {"MatchedObjectId": str(oid), "MatchedObjectDescriptor": {
        "PositionID": f"X-{oid}", "PositionTitle": title, "PositionURI": f"https://www.usajobs.gov/job/{oid}",
        "PositionLocationDisplay": locs[0] if locs else "", "OrganizationName": org, "DepartmentName": "DOD",
        "PositionLocation": [{"LocationName": l} for l in locs],
        "PublicationStartDate": "2026-11-18T00:00:00.0000", "ApplicationCloseDate": "2026-12-01",
        "QualificationSummary": "Basic <b>lab</b> skills",
        "PositionRemuneration": [{"MinimumRange": "40000", "MaximumRange": "52000", "RateIntervalCode": "Per Year"}],
        "JobGrade": [{"Code": grade}],
        "UserArea": {"Details": {"JobSummary": "Support lab work", "MajorDuties": ["Pipette", "Log samples"],
                                 "LowGrade": low, "HighGrade": "07", "Requirements": "Bachelor's degree",
                                 "Education": "B.S.", "Evaluations": "Resume review",
                                 "WhoMayApply": {"Name": "Public"}}}}}


class FakeApi:
    def __init__(self, corpus, fail=None, per_page=2):
        self.corpus, self.fail, self.calls, self.per_page = corpus, fail or {}, [], per_page

    def __call__(self, url, headers):
        q = {k: v[0] for k, v in parse_qs(unquote(urlsplit(url).query)).items()}
        key = q.get("Keyword", "series")
        self.calls.append((key, int(q["Page"]), q, headers))
        if key in self.fail:
            raise self.fail[key]
        rows = self.corpus.get(key, [])
        lo = (int(q["Page"]) - 1) * self.per_page
        return {"SearchResult": {"SearchResultCountAll": len(rows),
                                 "SearchResultItems": rows[lo:lo + self.per_page]}}


class SearchTests(unittest.TestCase):
    def test_query_plan_and_headers(self):
        http = FakeApi({})
        u.search_all(CREDS, http)
        self.assertEqual([k for k, *_ in http.calls], ["series", *u.KEYWORDS])
        q = http.calls[0][2]
        self.assertEqual(q["JobCategoryCode"], ";".join(u.SERIES))
        self.assertEqual((q["HiringPath"], q["ResultsPerPage"]), ("public;student", "500"))
        h = http.calls[0][3]
        self.assertEqual((h["Host"], h["User-Agent"], h["Authorization-Key"]),
                         ("data.usajobs.gov", "me@example.com", "secret-key"))
        self.assertIn("0850", u.SERIES)
        self.assertNotIn("0401", u.SERIES)

    def test_pagination_until_count_all(self):
        http = FakeApi({"electronics engineer": [item(i) for i in range(5)]})
        cands, stats = u.search_all(CREDS, http, plan=[{"Keyword": "electronics engineer"}])
        self.assertEqual([p for _, p, *_ in http.calls], [1, 2, 3])
        self.assertEqual(len(cands), 5)
        self.assertEqual(stats["usajobs_requests"], 3)

    def test_page_cap(self):
        http = FakeApi({"electronics engineer": [item(i) for i in range(100)]}, per_page=1)
        u.search_all(CREDS, http, plan=[{"Keyword": "electronics engineer"}])
        self.assertEqual(len(http.calls), u.MAX_PAGES)

    def test_dedupe_by_id_across_queries(self):
        http = FakeApi({"series": [item(1), item(2)], "electronics engineer": [item(2), item(3)]})
        cands, _ = u.search_all(CREDS, http)
        self.assertEqual(sorted(c.source_id for c in cands), ["usajobs:1", "usajobs:2", "usajobs:3"])

    def test_failing_query_is_isolated(self):
        http = FakeApi({"electronics engineer": [item(1)]}, fail={"series": OSError("down")})
        cands, stats = u.search_all(CREDS, http)
        self.assertEqual(len(cands), 1)
        self.assertEqual(stats["usajobs_failed"], 1)

    def test_auth_error_stops_everything(self):
        http = FakeApi({}, fail={"series": urllib.error.HTTPError("u", 401, "no", {}, None)})
        u.search_all(CREDS, http)
        self.assertEqual(len(http.calls), 1)

    def test_logs_never_contain_secrets(self):
        http = FakeApi({}, fail={"series": OSError("key secret-key me@example.com")})
        with self.assertLogs("autopilot.usajobs_search", "INFO") as cm:
            u.search_all(CREDS, http)
        text = "\n".join(cm.output)
        self.assertNotIn("secret-key", text)
        self.assertNotIn("me@example.com", text)


class FilterTests(unittest.TestCase):
    def test_grade_filter(self):
        self.assertIsNotNone(u.to_candidate(item(1, low="07")))
        self.assertIsNone(u.to_candidate(item(2, low="09")))
        self.assertIsNone(u.to_candidate(item(3, grade="GP", low="11")))
        self.assertIsNotNone(u.to_candidate(item(4, grade="WG", low="11")))   # other pay plans are not graded GS
        self.assertIsNotNone(u.to_candidate(item(5, low="")))

    def test_multi_location_drops_places_abroad_only(self):
        c = u.to_candidate(item(1, locs=("Boston, Massachusetts", "Okinawa, Japan", "Austin, Texas",
                                         "Rockville, Maryland")))
        self.assertEqual(c.location, "Boston, Massachusetts; Austin, Texas; Rockville, Maryland")

    def test_no_us_location_drops(self):
        self.assertIsNone(u.to_candidate(item(1, locs=("Okinawa, Japan", "Remote, Netherlands"))))

    def test_remote_kept(self):
        c = u.to_candidate(item(1, locs=("Austin, Texas", "Anywhere in the U.S. (remote job)")))
        self.assertEqual(c.location, "Austin, Texas; Anywhere in the U.S. (remote job)")

    def test_display_fallback(self):
        it = item(1)
        it["MatchedObjectDescriptor"]["PositionLocation"] = []
        it["MatchedObjectDescriptor"]["PositionLocationDisplay"] = "Seattle, Washington"
        self.assertEqual(u.to_candidate(it).location, "Seattle, Washington")

    def test_candidate_fields(self):
        c = u.to_candidate(item(9))
        self.assertEqual((c.company, c.title, c.source, c.source_id, c.date, c.url),
                         ("Naval Research Laboratory", "Electronics Engineer", "usajobs", "usajobs:9",
                          "2026-11-18", "https://www.usajobs.gov/job/9"))

    def test_company_falls_back_to_department(self):
        self.assertEqual(u.to_candidate(item(1, org="")).company, "DOD")

    def test_federal_titles_pass_relevance(self):
        from autopilot.scrape import relevance
        for t in ("Student Trainee (Electronics Engineering)", "Pathways Intern (Electrical Engineer)",
                  "Electronics Engineer Intern", "Student Trainee (Engineering)"):
            self.assertIsNotNone(relevance(t), t)
        for t in ("Student Trainee (Accounting)", "Budget Analyst", "Software Engineer Intern"):
            self.assertIsNone(relevance(t), t)


class CredentialTests(unittest.TestCase):
    def test_file_first_then_keychain_then_none(self):
        import json
        from unittest import mock
        d = Path(tempfile.mkdtemp())
        f = d / "usajobs.json"
        with mock.patch("autopilot.vault.get_secret", return_value=None) as kc:
            self.assertIsNone(u.get_credentials(f))                       # no file, empty Keychain
            f.write_text(json.dumps({"email": "", "api_key": ""}))
            self.assertIsNone(u.get_credentials(f))                       # the shipped example (empty values)
            f.write_text(json.dumps({"email": "a@b.c", "api_key": "KEY"}))
            kc.reset_mock()
            self.assertEqual(u.get_credentials(f), ("KEY", "a@b.c"))
            kc.assert_not_called()                                        # the file wins, Keychain untouched
            f.write_text("not json")
            self.assertIsNone(u.get_credentials(f))                       # unreadable file falls through
        with mock.patch("autopilot.vault.get_secret", side_effect=lambda svc, acct: {"api_key": "K2",
                                                                                      "email": "e@x.y"}[acct]):
            f.unlink()
            self.assertEqual(u.get_credentials(f), ("K2", "e@x.y"))       # Keychain fallback

    def test_unreadable_file_is_logged_without_the_key(self):
        from unittest import mock
        f = Path(tempfile.mkdtemp()) / "usajobs.json"
        f.write_text('{"api_key": "SECRETKEY", broken')
        with mock.patch("autopilot.vault.get_secret", return_value=None), \
                self.assertLogs("autopilot.usajobs_search", "WARNING") as cm:
            u.get_credentials(f)
        self.assertNotIn("SECRETKEY", "\n".join(cm.output))

    def test_example_file_is_empty(self):
        import json
        ex = Path(u.__file__).with_name("usajobs.example.json")
        self.assertEqual(json.loads(ex.read_text()), {"email": "", "api_key": ""})


class DetailTests(unittest.TestCase):
    def test_text_has_header_and_sections(self):
        t = u.to_text(item(1))
        for s in ("Electronics Engineer", "Organization: Naval Research Laboratory", "GS 05-07",
                  "$40000 - $52000 Per Year", "Closes: 2026-12-01", "Who may apply: Public",
                  "Summary:\nSupport lab work", "- Pipette", "Basic lab skills", "Bachelor's degree", "Resume review"):
            self.assertIn(s, t)

    def test_cached_then_page_fallback(self):
        p = Path(tempfile.mkdtemp()) / "c.json"
        c = SourceCache(p)
        c.put("usajobs:1", {"text": "CACHED TEXT"})
        c.save()
        self.assertEqual(u.fetch_detail("usajobs:1", p, fetch_page=lambda url: 1 / 0), "CACHED TEXT")
        got = []
        out = u.fetch_detail("usajobs:2", p, fetch_page=lambda url: got.append(url) or "<p>Public page</p>")
        self.assertEqual(got, ["https://www.usajobs.gov/job/2"])
        self.assertIn("Public page", out)
        with self.assertRaises(RuntimeError):
            u.fetch_detail("usajobs:3", p, fetch_page=lambda url: "")

    def test_source_id_validation(self):
        for bad in ("usajobs:../x", "usajobs:1/2", "-usajobs:1", "usajobs:abc", "usajobs:--x", "usajobs:", "adzuna:1"):
            with self.assertRaises(ValueError, msg=bad):
                u.fetch_detail(bad, "/nonexistent.json")

    def test_fetch_posting_branch(self):
        s = make_root(Path(tempfile.mkdtemp()))
        c = SourceCache(s.source_cache)
        c.put("usajobs:1", {"text": "FED TEXT"})
        c.save()
        cand = u.to_candidate(item(1))
        self.assertEqual(fetch_posting(s, cand, runner=None, browser_text=None), "FED TEXT")


if __name__ == "__main__":
    unittest.main()
