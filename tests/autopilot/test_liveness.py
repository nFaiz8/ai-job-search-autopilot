import unittest

from autopilot.liveness import check


def fake(table):
    calls = []

    def fetch(url, method, body):
        calls.append(url)
        return table.get(url, (0, ""))
    fetch.calls = calls
    return fetch


GH = "https://boards-api.greenhouse.io/v1/boards/acme/jobs/123"
WD = "https://amat.wd1.myworkdayjobs.com/wday/cxs/amat/External/job/Gloucester/EE-Intern_R1"


class LivenessTests(unittest.TestCase):
    def test_greenhouse_404_is_closed_200_open_429_unknown(self):
        url = "https://job-boards.greenhouse.io/acme/jobs/123"
        self.assertEqual(check(url, fake({GH: (404, "")})), "closed")
        self.assertEqual(check(url, fake({GH: (200, "{}")})), "open")
        self.assertEqual(check(url, fake({GH: (429, "")})), "unknown")

    def test_company_page_with_gh_jid_never_guesses_a_board(self):
        f = fake({})
        self.assertEqual(check("https://www.acme.com/open-roles/123?gh_jid=123", f), "unknown")
        self.assertFalse(any("boards-api" in c for c in f.calls))

    def test_workday_apply_suffix_and_locale_are_stripped(self):
        url = "https://amat.wd1.myworkdayjobs.com/en-US/External/job/Gloucester/EE-Intern_R1/apply"
        self.assertEqual(check(url, fake({WD: (200, '{"jobPostingInfo": {}}')})), "open")
        self.assertEqual(check(url, fake({WD: (404, "")})), "closed")

    def test_ashby_closed_when_id_missing_from_board(self):
        board = "https://api.ashbyhq.com/posting-api/job-board/acme"
        url = "https://jobs.ashbyhq.com/acme/045d97eb-5efd-4e35-90f5-65eebe3363f4"
        self.assertEqual(check(url, fake({board: (200, '{"jobs": [{"id": "045d97eb-5efd-4e35-90f5-65eebe3363f4"}]}')})), "open")
        self.assertEqual(check(url, fake({board: (200, '{"jobs": []}')})), "closed")

    def test_other_portal_only_closed_on_wording_or_404(self):
        url = "https://x.applytojob.com/apply/1/Intern"
        self.assertEqual(check(url, fake({url: (200, "This position is no longer available.")})), "closed")
        self.assertEqual(check(url, fake({url: (200, "Apply now")})), "unknown")
        self.assertEqual(check(url, fake({url: (0, "")})), "unknown")


if __name__ == "__main__":
    unittest.main()
