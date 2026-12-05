import unittest

from autopilot.models import Answers, Candidate, Evaluation, Field, FormPage


class RoundTrip(unittest.TestCase):
    def test_candidate_key_and_roundtrip(self):
        c = Candidate(company="Atoms", title="Electrical Engineering Intern", location="San Francisco, CA",
                      url="https://job-boards.greenhouse.io/atoms/jobs/8869094002", source="ats-boards",
                      source_id="greenhouse:atoms:8869094002", date="2026-10-01")
        self.assertEqual(c.key, "atoms_electrical-engineering-intern")
        self.assertEqual(Candidate.from_dict(c.to_dict()), c)

    def test_formpage_nested_fields(self):
        p = FormPage(url="u", ats="lever", index=0, fields=[
            Field(key="name", label="Full name", kind="text", required=True, selector='[name="name"]')])
        back = FormPage.from_dict(p.to_dict())
        self.assertIsInstance(back.fields[0], Field)
        self.assertEqual(back, p)

    def test_evaluation_and_answers(self):
        e = Evaluation(key="k", score=72, veto="pass")
        self.assertEqual(Evaluation.from_dict(e.to_dict()), e)
        a = Answers(values={"name": "Alex Rivera"}, unknown=["q1"])
        self.assertEqual(Answers.from_dict(a.to_dict()), a)
