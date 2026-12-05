import base64
import json
import tempfile
import unittest
from pathlib import Path

from autopilot import decisions as D
from autopilot.paths import Settings

COMPANIES = [("rugged robotics", "Rugged Robotics", ["Electrical Engineering Intern/Co-op"]),
             ("mill", "Mill", ["Electrical Engineering Intern"]),
             ("core states group", "Core States Group", [])]


def msg(frm, subject, body="", mid="m1"):
    data = base64.urlsafe_b64encode(body.encode()).decode()
    return {"id": mid, "payload": {"headers": [{"name": "From", "value": frm}, {"name": "Subject", "value": subject}],
                                   "body": {"data": data}}}


class Norm(unittest.TestCase):
    def test_strips_suffixes(self):
        self.assertEqual(D.norm("Acme, Inc."), "acme")
        self.assertEqual(D.norm("Foo Bar LLC"), "foo bar")
        self.assertEqual(D.norm("Co"), "co")


class Match(unittest.TestCase):
    def test_sender_display_name(self):
        r = D.match_company("Rugged Robotics Recruiting", "gmail.com", "Hello", "", COMPANIES)
        self.assertEqual(r[0][1], "Rugged Robotics")

    def test_sender_domain(self):
        r = D.match_company("Talent", "ruggedrobotics.com", "Hello", "", COMPANIES)
        self.assertEqual(r[0][1], "Rugged Robotics")

    def test_ats_needs_name_in_subject_or_body(self):
        self.assertIsNone(D.match_company("Jobs", "greenhouse-mail.io", "Update", "other company text", COMPANIES))
        r = D.match_company("Jobs", "greenhouse-mail.io", "Update", "Thanks from Rugged Robotics team", COMPANIES)
        self.assertEqual(r[0][1], "Rugged Robotics")

    def test_no_match(self):
        self.assertIsNone(D.match_company("Newsletter", "news.example.com", "Weekly digest", "hello", COMPANIES))

    def test_short_name_in_body_of_unrelated_sender_ignored(self):
        self.assertIsNone(D.match_company("Bob", "example.com", "Hi", "we went to the mill", COMPANIES))

    def test_word_boundary(self):
        self.assertIsNone(D.match_company("Bob", "example.com", "Millions of jobs", "", COMPANIES))


class Classify(unittest.TestCase):
    def test_each_class(self):
        self.assertEqual(D.classify("Offer", "We are pleased to offer you the role"), "OFFER")
        self.assertEqual(D.classify("Next", "Please share your availability"), "INTERVIEW")
        self.assertEqual(D.classify("Test", "Complete this HackerRank test"), "ASSESSMENT")
        self.assertEqual(D.classify("Update", "Unfortunately we are not moving forward"), "REJECTED")

    def test_precedence(self):
        self.assertEqual(D.classify("x", "offer letter attached; unfortunately other candidates, interview"), "OFFER")
        self.assertEqual(D.classify("x", "interview and a coding challenge"), "INTERVIEW")
        self.assertEqual(D.classify("x", "coding challenge. unfortunately"), "ASSESSMENT")

    def test_receipt_only_ignored(self):
        self.assertIsNone(D.classify("Application received", "Thank you for applying. We have received your application."))
        self.assertIsNone(D.classify("Thanks for applying", "We will review it and share next steps if you fit."))

    def test_receipt_with_rejection_or_interview(self):
        self.assertEqual(D.classify("Update", "Thank you for applying. Unfortunately we will not be moving forward."), "REJECTED")
        self.assertEqual(D.classify("Hi", "Thank you for applying. We would like to schedule a call."), "INTERVIEW")

    def test_boilerplate_interview_and_next_steps_not_interview(self):
        self.assertIsNone(D.classify("Thanks", "Thank you for applying. We will contact candidates we wish to interview."))
        self.assertIsNone(D.classify("Thanks", "Application received. If your experience aligns, we'll be in touch to schedule an interview."))
        self.assertEqual(D.classify("Update", "We decided not to move forward with your candidacy. We will reach out with updates on next steps."), "REJECTED")

    def test_real_invite_is_interview(self):
        self.assertEqual(D.classify("Hi", "Thank you for applying. We would like to invite you to an interview next week."), "INTERVIEW")

    def test_account_mail_ignored(self):
        self.assertIsNone(D.classify("Verify your email", "Please verify your email to continue the interview process"))
        self.assertIsNone(D.classify("Password reset", "unfortunately"))

    def test_no_keywords(self):
        self.assertIsNone(D.classify("Hello", "Just saying hi"))


class Evaluate(unittest.TestCase):
    def test_rejection_with_role_from_tracker(self):
        d = D.evaluate(msg("Rugged Robotics <jobs@ruggedrobotics.com>", "Your application", "Unfortunately, we will not be moving forward."), COMPANIES)
        self.assertEqual((d["company"], d["cls"], d["role"]), ("Rugged Robotics", "REJECTED", "Electrical Engineering Intern/Co-op"))
        self.assertTrue(D.format_text(d).startswith("JOB UPDATE: Rugged Robotics - Electrical Engineering Intern/Co-op : REJECTED. "))

    def test_role_falls_back_to_subject(self):
        d = D.evaluate(msg("Core States <hr@corestatesgroup.com>", "Interview invite", "schedule a call"), COMPANIES)
        self.assertEqual(d["role"], "Interview invite")

    def test_receipt_only_is_none(self):
        self.assertIsNone(D.evaluate(msg("Rugged Robotics <jobs@ruggedrobotics.com>", "Application received",
                                         "Thank you for applying. We have received your application."), COMPANIES))

    def test_no_match_is_none(self):
        self.assertIsNone(D.evaluate(msg("Other Co <a@other.com>", "Interview", "interview"), COMPANIES))

    def test_text_capped(self):
        d = D.evaluate(msg("Rugged Robotics <j@ruggedrobotics.com>", "x" * 500, "interview"), COMPANIES)
        self.assertLessEqual(len(D.format_text(d)), 300)


class FakeSvc:
    def __init__(self, msgs):
        self.msgs = {m["id"]: m for m in msgs}

    def users(self): return self
    def messages(self): return self

    def list(self, **kw):
        self.cur = [{"id": i} for i in self.msgs]
        return self

    def get(self, userId, id, format):
        self.cur = self.msgs[id]
        return self

    def execute(self):
        return {"messages": self.cur} if isinstance(self.cur, list) else self.cur


class Run(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.s = Settings.for_root(Path(self.tmp.name))
        self.s.autopilot.mkdir()
        self.s.tracker.write_text("date,company,role,status\n2026-10-10,Rugged Robotics Inc,EE Intern,applied\n")
        self.m = msg("Rugged Robotics <j@ruggedrobotics.com>", "Update", "Unfortunately we will not be moving forward.", "a1")
        self.state = self.s.autopilot / "decisions_state.json"

    def tearDown(self):
        self.tmp.cleanup()

    def test_dry_run_prints_and_writes_nothing(self):
        out, sent = [], []
        D.run(self.s, dry_run=True, service=FakeSvc([self.m]), send=lambda t: sent.append(t) or True, out=out.append)
        self.assertEqual(sent, [])
        self.assertIn("REJECTED", out[0])
        self.assertFalse(self.state.exists())

    def test_success_marks_processed_once(self):
        sent = []
        D.run(self.s, service=FakeSvc([self.m]), send=lambda t: sent.append(t) or True)
        D.run(self.s, service=FakeSvc([self.m]), send=lambda t: sent.append(t) or True)
        self.assertEqual(len(sent), 1)
        self.assertEqual(json.loads(self.state.read_text())["processed"], ["a1"])
        self.assertIn("a1", (self.s.logs / "decisions.log").read_text())

    def test_failed_text_retried(self):
        D.run(self.s, service=FakeSvc([self.m]), send=lambda t: False)
        self.assertEqual(json.loads(self.state.read_text())["processed"], [])
        sent = []
        D.run(self.s, service=FakeSvc([self.m]), send=lambda t: sent.append(t) or True)
        self.assertEqual(len(sent), 1)

    def test_cap_and_summary(self):
        msgs = [msg("Rugged Robotics <j@ruggedrobotics.com>", f"Update {i}", "Unfortunately", f"id{i}") for i in range(12)]
        sent = []
        D.run(self.s, service=FakeSvc(msgs), send=lambda t: sent.append(t) or True)
        self.assertEqual(len(sent), 11)
        self.assertIn("2 more", sent[-1])

    def test_gmail_unavailable_texts_once_per_day(self):
        sent = []
        import autopilot.decisions as mod
        orig, mod._service = mod._service, lambda: None
        try:
            self.assertEqual(D.run(self.s, send=lambda t: sent.append(t) or True), 0)
            D.run(self.s, send=lambda t: sent.append(t) or True)
        finally:
            mod._service = orig
        self.assertEqual(sent, ["Gmail token needs re-auth"])




class ReceiptHedge(unittest.TestCase):
    def test_receipt_with_conditional_other_candidates_is_not_a_rejection(self):
        from autopilot.decisions import classify
        body = ("Thank you for applying! We've received your application and will reach out once our team has "
                "reviewed it. No matter the outcome, whether we move forward with your candidacy or choose to "
                "advance other candidates, we're committed to informing you of our decision.")
        self.assertIsNone(classify("Scout Motors | Application Received: Intern, Engineering", body))

    def test_real_rejection_after_receipt_wording_still_counts(self):
        from autopilot.decisions import classify
        body = ("Thank you for applying. We have received your application and reviewed it carefully. "
                "Unfortunately, we have decided to pursue other candidates for this role.")
        self.assertEqual(classify("Your application", body), "REJECTED")


class LimitRejection(unittest.TestCase):
    def test_too_many_applications_is_detected_without_a_number(self):
        lim = D.limit_from_rejection("Your application", "Unfortunately we cannot proceed: you have submitted too many applications.")
        self.assertEqual((lim["max"], lim["window_days"]), (None, None))
        self.assertIn("too many applications", lim["quote"])

    def test_number_and_window_are_parsed_when_stated(self):
        lim = D.limit_from_rejection("Update", "We allow no more than 4 applications in a 30 day period.")
        self.assertEqual((lim["max"], lim["window_days"]), (4, 30))
        lim = D.limit_from_rejection("Update", "Candidates may submit up to three applications per month.")
        self.assertEqual((lim["max"], lim["window_days"]), (3, 30))
        lim = D.limit_from_rejection("Update", "You exceeded the maximum number of applications: only 2 applications every 2 weeks.")
        self.assertEqual((lim["max"], lim["window_days"]), (2, 14))

    def test_ordinary_rejections_are_not_limit_rejections(self):
        self.assertIsNone(D.limit_from_rejection("Update", "Unfortunately we decided to pursue other candidates."))
        self.assertIsNone(D.limit_from_rejection("Update", "We received many applications for this role."))

    def test_evaluate_flags_only_rejections(self):
        body = "Unfortunately, we will not be moving forward. You applied to too many applications."
        d = D.evaluate(msg("Rugged Robotics <jobs@ruggedrobotics.com>", "Your application", body), COMPANIES)
        self.assertEqual(d["cls"], "REJECTED")
        self.assertIn("limit", d)
        self.assertIn("too many applications", D.format_text(d))
        plain = D.evaluate(msg("Rugged Robotics <jobs@ruggedrobotics.com>", "Your application", "Unfortunately, we will not be moving forward."), COMPANIES)
        self.assertNotIn("limit", plain)

    def test_run_logs_and_records_a_stated_cap(self):
        from autopilot.caps import load_caps
        with tempfile.TemporaryDirectory() as tmp:
            s = Settings.for_root(Path(tmp))
            s.autopilot.mkdir()
            s.tracker.write_text("date,company,role,status\n2026-10-10,Rugged Robotics Inc,EE Intern,applied\n")
            m = msg("Rugged Robotics <j@ruggedrobotics.com>", "Update",
                    "Unfortunately we will not be moving forward. We allow no more than 4 applications in 30 days.", "a1")
            out = []
            D.run(s, service=FakeSvc([m]), send=lambda t: True, out=out.append)
            self.assertTrue(any("too many applications" in o for o in out))
            self.assertIn("application limit", (s.logs / "decisions.log").read_text())
            self.assertEqual(load_caps(s.caps_file)["rugged robotics"], (4, 30))
            # no number stated: logged, nothing recorded
            s.caps_file.unlink()
            m2 = msg("Rugged Robotics <j@ruggedrobotics.com>", "Update", "Unfortunately, you submitted too many applications.", "a2")
            D.run(s, service=FakeSvc([m2]), send=lambda t: True, out=out.append)
            self.assertFalse(s.caps_file.exists())


if __name__ == "__main__":
    unittest.main()
