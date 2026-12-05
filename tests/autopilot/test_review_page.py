import json
import tempfile
import unittest
import unittest.mock
from pathlib import Path

from autopilot import review_page as rp
from autopilot.chrome_queue import REQUEUED
from autopilot.ledger import Accounts, Tracker
from autopilot.paths import Settings

HEADER = "date,company,sector,role,role_type,channel,status,contact_person,fit_rating,notes,cv_file,cover_letter_file,source,deadline\n"


def row(company, status="drafted", notes="autopilot 2026-11-20 parked - x", source="https://x.example/j", role="EE Intern"):
    return {"date": "2026-11-20", "company": company, "role": role, "status": status, "fit_rating": "80",
            "notes": notes, "source": source, "deadline": ""}


def q(company, question, options=(), role="EE Intern"):
    return {"question": question, "options": list(options), "company": company, "role": role, "asked_at": 1.0}


class BuildDocsTests(unittest.TestCase):
    def build(self, rows, pending=None):
        return rp.build_docs(rows, pending or {}, "2026-11-28")

    def test_sent_row_is_a_picked_job_with_a_submitted_status(self):
        docs = self.build([row("Base", status="applied")])
        key = rp.key_of("Base", "EE Intern")
        self.assertEqual(docs[("jobs", key)]["company"], "Base")
        self.assertEqual(docs[("decisions", key)]["decision"], "pick")
        self.assertEqual(docs[("status", key)], {"status": "submitted", "date": "2026-11-20"})

    def test_needs_you_without_a_question_is_held_with_its_note(self):
        docs = self.build([row("Neura", notes="autopilot 2026-11-20 parked - x; needs_you: security code email")])
        st = docs[("status", rp.key_of("Neura", "EE Intern"))]
        self.assertEqual(st["status"], "held")
        self.assertIn("security code email", st["note"])

    def test_pending_question_becomes_open_questions_not_a_hold(self):
        pending = {"Q11": q("Rocket Lab", "Have you previously interviewed at Rocket Lab?", ["Yes", "No"])}
        docs = self.build([row("Rocket Lab", notes="autopilot parked - x; needs_you: question")], pending)
        key = rp.key_of("Rocket Lab", "EE Intern")
        self.assertNotIn(("status", key), docs)
        pv = docs[("previews", key)]["preview"]
        self.assertEqual(pv["unknown"], ["Have you previously interviewed at Rocket Lab?"])
        self.assertEqual(pv["options"], {"Have you previously interviewed at Rocket Lab?": ["Yes", "No"]})

    def test_pending_question_without_a_tracker_row_still_shows(self):
        docs = self.build([], {"Q3": q("Varda", "Are you a US person?", ["Yes", "No"], role="Avionics Intern")})
        key = rp.key_of("Varda", "Avionics Intern")
        self.assertEqual(docs[("jobs", key)]["company"], "Varda")
        self.assertEqual(docs[("previews", key)]["preview"]["unknown"], ["Are you a US person?"])

    def test_requeued_job_is_back_in_the_queue(self):
        notes = f"autopilot parked - x; needs_you: question; {REQUEUED} 2026-11-28"
        docs = self.build([row("Zoox", notes=notes)])
        self.assertNotIn(("status", rp.key_of("Zoox", "EE Intern")), docs)

    def test_skipped_and_closed_rows(self):
        docs = self.build([row("Skip", notes="autopilot parked - x; user: skip"),
                           row("Gone", notes="autopilot parked - x; chrome 2026-11-21 posting closed")])
        self.assertEqual(docs[("decisions", rp.key_of("Skip", "EE Intern"))]["decision"], "skip")
        self.assertEqual(docs[("status", rp.key_of("Gone", "EE Intern"))]["status"], "closed")

    def test_workday_job_gets_an_active_account_card(self):
        docs = self.build([row("Amat", source="https://amat.wd1.myworkdayjobs.com/External/job/1")])
        self.assertEqual(docs[("workday", "amat-w")]["status"], "active")


class AccountCardTests(unittest.TestCase):
    WD = "https://amat.wd1.myworkdayjobs.com/External/job/1"

    def test_job_stopped_at_workday_sign_in_shows_an_account_card_not_a_hold(self):
        notes = "autopilot needs account (workday); chrome needs_you: account needed: Workday sign-in/create-account page"
        docs = rp.build_docs([row("Amat", notes=notes, source=self.WD), row("Amat", role="ME Intern", notes=notes, source=self.WD)],
                             {}, "2026-11-28")
        self.assertNotIn(("status", rp.key_of("Amat", "EE Intern")), docs)
        card = docs[("workday", "amat-w")]
        self.assertEqual((card["status"], card["jobs"], card["roles"]), ("", 2, ["EE Intern", "ME Intern"]))
        self.assertEqual(card["url"], self.WD)
        self.assertTrue(card["email"])

    def test_account_made_after_the_stop_clears_the_card(self):
        notes = f"autopilot needs account (workday); needs_you: account needed: Workday sign-in; {REQUEUED} 2026-11-28"
        docs = rp.build_docs([row("Amat", notes=notes, source=self.WD)], {}, "2026-11-28")
        self.assertEqual(docs[("workday", "amat-w")]["status"], "active")


class DiffTests(unittest.TestCase):
    def test_only_changed_docs_are_sent_and_vanished_ones_deleted(self):
        docs = {("jobs", "a"): {"x": 1}, ("jobs", "b"): {"x": 2}}
        writes, state = rp.diff(docs, {})
        self.assertEqual(len(writes), 2)
        docs2 = {("jobs", "a"): {"x": 1}, ("jobs", "c"): {"x": 3}}
        writes2, state2 = rp.diff(docs2, state)
        self.assertEqual(sorted((w["op"], w["doc_id"]) for w in writes2), [("delete", "b"), ("set", "c")])
        self.assertEqual(set(state2), {"jobs/a", "jobs/c"})


class ApplyAnswersTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.s = Settings.for_root(self.root)
        self.base = self.root / "autopilot"
        self.base.mkdir()
        self.s.tracker.write_text(HEADER + "2026-11-20,Rocket Lab,,EE Intern,internship,online,drafted,,80,"
                                  "\"autopilot parked - x; needs_you: question\",cv/main_rl.tex,,https://x/rl,\n")
        (self.base / "ask-state.json").write_text(json.dumps({"counter": 12, "pending": {
            "Q11": q("Rocket Lab", "Have you previously interviewed at Rocket Lab?", ["Yes", "No"]),
            "Q12": q("Rocket Lab", "Which shift?", ["Day", "Night"])}}))
        self.key = rp.key_of("Rocket Lab", "EE Intern")

    def test_answer_is_saved_dropped_from_pending_and_the_job_requeued(self):
        n = rp.apply_answers({self.key: {"answers": [{"q": "Have you previously interviewed at Rocket Lab?", "a": "no"}]}},
                             self.s, self.base, "2026-11-28")
        self.assertEqual(n, 1)
        saved = json.loads((self.base / "user-answers.json").read_text())
        self.assertEqual(saved["have you previously interviewed at rocket lab"]["answer"], "No")
        self.assertEqual(set(json.loads((self.base / "ask-state.json").read_text())["pending"]), {"Q12"})
        self.assertIn(f"{REQUEUED} 2026-11-28", Tracker(self.s.tracker).rows()[0]["notes"])

    def test_answer_matching_no_option_stays_pending(self):
        n = rp.apply_answers({self.key: {"answers": [{"q": "Which shift?", "a": "whenever"}]}}, self.s, self.base, "2026-11-28")
        self.assertEqual(n, 0)
        self.assertIn("Q12", json.loads((self.base / "ask-state.json").read_text())["pending"])
        self.assertNotIn(REQUEUED, Tracker(self.s.tracker).rows()[0]["notes"])


class ApplyAccountsTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.s = Settings.for_root(self.root)
        (self.root / "autopilot").mkdir()
        wd = "https://amat.wd1.myworkdayjobs.com/External/job/1"
        self.s.tracker.write_text(HEADER + f"2026-11-20,Amat,,EE Intern,internship,online,drafted,,80,\"autopilot needs account "
                                  f"(workday); needs_you: account needed: Workday sign-in\",cv/main_a.tex,,{wd},\n"
                                  f"2026-11-20,Zoox,,EE Intern,internship,online,drafted,,80,\"autopilot parked - x\",cv/main_z.tex,,"
                                  "https://zoox.wd1.myworkdayjobs.com/x/job/2,\n")

    def test_made_account_marks_the_tenant_active_and_requeues_its_jobs(self):
        n = rp.apply_accounts({"amat": {"tenant": "amat", "made": True}, "zoox": {"tenant": "zoox", "made": True},
                               "x": {"made": False}}, self.s, "2026-11-28")
        self.assertEqual(n, 1)
        self.assertEqual(Accounts(self.s.accounts).get("amat")["status"], "active")
        self.assertIsNone(Accounts(self.s.accounts).get("zoox"))
        rows = Tracker(self.s.tracker).rows()
        self.assertIn(REQUEUED, rows[0]["notes"])
        self.assertNotIn(REQUEUED, rows[1]["notes"])


if __name__ == "__main__":
    unittest.main()


class LiveAskTests(unittest.TestCase):
    """Questions go to the page as they are asked; answers come back on the 15-minute sync."""

    def test_push_now_is_a_no_op_outside_the_real_autopilot_dir(self):
        with tempfile.TemporaryDirectory() as d:
            with unittest.mock.patch.object(rp, "push") as push:
                self.assertFalse(rp.push_now(Path(d)))
            push.assert_not_called()

    def test_push_now_swallows_server_errors(self):
        with tempfile.TemporaryDirectory() as d:
            lock = Path(d) / ".review-lock"
            with unittest.mock.patch.object(rp, "CONFIG", Path(d) / "review-page.json"), \
                    unittest.mock.patch.object(rp, "LOCK", lock), \
                    unittest.mock.patch.object(rp, "push", side_effect=SystemExit("HTTP 403")):
                (Path(d) / "review-page.json").write_text("{}")
                self.assertFalse(rp.push_now(rp.BASE))

    def test_push_now_pushes_when_configured(self):
        with tempfile.TemporaryDirectory() as d:
            with unittest.mock.patch.object(rp, "CONFIG", Path(d) / "review-page.json"), \
                    unittest.mock.patch.object(rp, "LOCK", Path(d) / ".review-lock"), \
                    unittest.mock.patch.object(rp, "push", return_value=1) as push:
                (Path(d) / "review-page.json").write_text("{}")
                self.assertTrue(rp.push_now(rp.BASE))
            push.assert_called_once()

    def test_push_now_can_be_turned_off(self):
        with tempfile.TemporaryDirectory() as d, unittest.mock.patch.dict("os.environ", {"AUTOPILOT_ASK_PUSH": "0"}):
            with unittest.mock.patch.object(rp, "CONFIG", Path(d) / "review-page.json"), \
                    unittest.mock.patch.object(rp, "push") as push:
                (Path(d) / "review-page.json").write_text("{}")
                self.assertFalse(rp.push_now(rp.BASE))
            push.assert_not_called()

    def test_sync_skips_the_pull_while_a_run_holds_the_lock(self):
        import os
        from autopilot import compat
        with tempfile.TemporaryDirectory() as d:
            settings = Settings.for_root(Path(d))
            settings.autopilot.mkdir(parents=True, exist_ok=True)
            fd = os.open(settings.lock, os.O_CREAT | os.O_RDWR)
            compat.lock(fd)
            try:
                with unittest.mock.patch.object(rp, "pull") as pull, \
                        unittest.mock.patch.object(rp, "push", return_value=2) as push:
                    self.assertEqual(rp.sync(settings, "2026-12-04"), 2)
                pull.assert_not_called()
                push.assert_called_once()
            finally:
                os.close(fd)

    def test_sync_pulls_then_pushes_when_no_run(self):
        with tempfile.TemporaryDirectory() as d:
            settings = Settings.for_root(Path(d))
            settings.autopilot.mkdir(parents=True, exist_ok=True)
            calls = []
            with unittest.mock.patch.object(rp, "pull", side_effect=lambda *a: calls.append("pull") or 3), \
                    unittest.mock.patch.object(rp, "push", side_effect=lambda *a: calls.append("push") or 1):
                self.assertEqual(rp.sync(settings, "2026-12-04"), 4)
            self.assertEqual(calls, ["pull", "push"])

    def test_secret_falls_back_to_the_environment(self):
        env = {"AUTOPILOT_REVIEW_SYNC_KEY": "k1", "AUTOPILOT_REVIEW_CF_ID": "id1"}
        with unittest.mock.patch.dict("os.environ", env), \
                unittest.mock.patch("keyring.get_password", return_value=None):
            self.assertEqual(rp._secret("autopilot-review-sync-key-sam"), "k1")
            self.assertEqual(rp._secret("autopilot-review-cf-id"), "id1")
            with self.assertRaises(SystemExit):
                rp._secret("autopilot-review-cf-secret")
