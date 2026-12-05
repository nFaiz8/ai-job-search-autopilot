import csv
import io
import tempfile
import unittest
from datetime import date
from pathlib import Path

from autopilot.denylist import DenyList
from autopilot.guards import match_option, no_surprises, pre_submit, validate_answers
from autopilot.ledger import Tracker
from autopilot.markers import Markers
from autopilot.models import Answers, Evaluation, Field, FormPage
from tests.autopilot import persona
from tests.autopilot.helpers import make_root

F = Field
TRACKER_COLS = ["date", "company", "sector", "role", "role_type", "channel", "status", "contact_person",
                "fit_rating", "notes", "cv_file", "cover_letter_file", "source", "deadline"]


def page(*fields):
    return FormPage(url="https://jobs.lever.co/x/y/apply", ats="lever", index=0, fields=list(fields))


def tracker_row(**cols):
    buf = io.StringIO()
    csv.writer(buf, lineterminator="\n").writerow([cols.get(c, "") for c in TRACKER_COLS])
    return buf.getvalue()


NAME = F(key="name", label="Full name", kind="text", required=True, selector='[name="name"]', max_length=20)
AUTH = F(key="auth", label="Authorized?", kind="radio", required=True, selector='[name="auth"]', options=["Yes", "No"])
TERMS = F(key="terms", label="Terms", kind="checkbox", required=True, selector='[name="terms"]',
          options=["Summer (May - August)", "Fall"])
CV = F(key="resume", label="Resume", kind="file", required=True, selector="#resume")
LOC = F(key="loc", label="Location", kind="combobox", required=False, selector="#loc")
SEL = F(key="gpa", label="GPA", kind="select", required=True, selector="#gpa", options=["Below 2.0", "2.0-2.5"])


class MatchOption(unittest.TestCase):
    def test_option_match_normalizes_whitespace_and_case(self):
        self.assertEqual(match_option(["Yes", "No"], " yes  "), "Yes")
        self.assertEqual(match_option(["US Citizen or  Permanent Resident"], "us citizen or permanent resident"),
                         "US Citizen or  Permanent Resident")
        self.assertIsNone(match_option(["Yes", "No"], "Maybe"))
        self.assertIsNone(match_option(["Yes, I agree"], "Yes"))      # no prefix matching

    def test_placeholder_option_is_never_offered(self):
        for text in ["Select...", "-- Select --", "Choose one", "Please select", "—", "-", "",
                     "(Select one)", "[Choose]", "Pick one", "Make a selection"]:
            with self.subTest(option=text):
                self.assertIsNone(match_option([text], text))

    def test_word_starting_with_placeholder_prefix_is_offered(self):
        self.assertEqual(match_option(["Selected by recruiter"], "Selected by recruiter"), "Selected by recruiter")
        self.assertEqual(match_option(["-5 years"], "-5 years"), "-5 years")
        self.assertEqual(match_option(["Selected by recruiter"], "Selected by recruiter"), "Selected by recruiter")


class Validate(unittest.TestCase):
    def test_complete_answers_pass(self):
        a = Answers(values={"name": "Alex Rivera", "auth": "yes", "terms": ["Summer (May - August)"],
                            "resume": "@cv", "gpa": "Below 2.0"})
        self.assertEqual(validate_answers(page(NAME, AUTH, TERMS, CV, SEL), a), [])

    def test_multiple_combobox_takes_a_list_single_combobox_does_not(self):
        opts = ["LinkedIn", "Other"]
        multi = F(key="m[]", label="Where?", kind="combobox", required=True, selector="#m", options=opts, multiple=True)
        single = F(key="s", label="Which?", kind="combobox", required=True, selector="#s", options=opts)
        self.assertEqual(validate_answers(page(multi, single), Answers(values={"m[]": ["LinkedIn", "Other"],
                                                                                "s": "Other"})), [])
        self.assertEqual(validate_answers(page(multi), Answers(values={"m[]": "LinkedIn"})), [])
        self.assertEqual(len(validate_answers(page(multi, single), Answers(values={"m[]": ["Podcast"],
                                                                                    "s": ["Other"]}))), 2)

    def test_unknown_required_parks(self):
        a = Answers(values={"name": "Alex Rivera"}, unknown=["auth"])
        probs = validate_answers(page(NAME, AUTH), a)
        self.assertTrue(any("unknown" in p and "Authorized?" in p for p in probs))

    def test_missing_required_and_bad_option_and_length(self):
        a = Answers(values={"auth": "Maybe", "name": "x" * 21})
        probs = validate_answers(page(NAME, AUTH, CV), a)
        self.assertEqual(len(probs), 3)

    def test_optional_unknown_is_fine_and_typeahead_any_text(self):
        a = Answers(values={"name": "Alex Rivera", "loc": "Springfield, NJ"}, unknown=[])
        self.assertEqual(validate_answers(page(NAME, LOC), a), [])
        self.assertEqual(validate_answers(page(NAME, LOC), Answers(values={"name": "F"}, unknown=["loc"])), [])

    def test_bad_file_token_and_answer_for_missing_field(self):
        a = Answers(values={"resume": "/etc/passwd", "ghost": "x"})
        probs = validate_answers(page(CV), a)
        self.assertEqual(len(probs), 2)

    def test_whitespace_only_answer_counts_as_missing(self):
        probs = validate_answers(page(NAME), Answers(values={"name": "   "}))
        self.assertEqual(probs, ["missing required field: Full name"])

    def test_required_box_must_be_ticked(self):
        agree = F(key="agree", label="Agree", kind="checkbox", required=True, selector="#agree")
        self.assertEqual(validate_answers(page(agree), Answers(values={"agree": False})),
                         ["required box not ticked: Agree"])
        self.assertEqual(validate_answers(page(agree), Answers(values={"agree": True})), [])

    def test_required_yes_no_question_accepts_a_truthful_no(self):
        spons = F(key="spons", label="Will you require sponsorship?", kind="yesno", required=True, selector="#s")
        for ok in (False, True, "No", "yes", " YES ", "false", "True"):
            with self.subTest(answer=ok):
                self.assertEqual(validate_answers(page(spons), Answers(values={"spons": ok})), [])
        for bad in ("maybe", 1, ["No"]):
            with self.subTest(answer=bad):
                self.assertEqual(validate_answers(page(spons), Answers(values={"spons": bad})),
                                 ["expected yes/no for: Will you require sponsorship?"])
        self.assertEqual(validate_answers(page(spons), Answers(values={})),
                         ["missing required field: Will you require sponsorship?"])

    def test_required_consent_checkbox_still_must_be_true(self):
        for kind in ("checkbox", "boolean"):
            consent = F(key="c", label="I consent", kind=kind, required=True, selector="#c")
            self.assertEqual(validate_answers(page(consent), Answers(values={"c": False})),
                             ["required box not ticked: I consent"])

    def test_optional_box_accepts_false(self):
        newsletter = F(key="news", label="Newsletter", kind="boolean", required=False, selector="#news")
        self.assertEqual(validate_answers(page(newsletter), Answers(values={"news": False})), [])

    def test_non_string_file_answer_is_a_problem_not_a_crash(self):
        for bad in (["@cv"], {"path": "@cv"}, 1):
            with self.subTest(answer=bad):
                self.assertEqual(validate_answers(page(CV), Answers(values={"resume": bad})),
                                 ["file field must be @cv or @cover: Resume"])

    def test_unsupported_kind_with_answer_is_rejected(self):
        skills = F(key="ms", label="Skills", kind="multiselect", required=False, selector="#ms")
        probs = validate_answers(page(skills), Answers(values={"ms": ["KiCad"]}))
        self.assertEqual(probs, ["unsupported field kind 'multiselect' for: Skills"])
        self.assertEqual(validate_answers(page(skills), Answers(values={})), [])

    def test_placeholder_options_are_not_offered(self):
        src = F(key="src", label="Source", kind="select", required=True, selector="#src",
                options=["Select...", "-- Select --", "Choose one", "Indeed"])
        for answer in ["Select...", "-- Select --", "Choose one"]:
            with self.subTest(answer=answer):
                self.assertEqual(len(validate_answers(page(src), Answers(values={"src": answer}))), 1)
        self.assertEqual(validate_answers(page(src), Answers(values={"src": "Indeed"})), [])


SCHOOL_NOTE = persona.GPA_NOTE      # profile.json candidate.gpa.note (the fake persona's, see persona.py)


class AnswerRules(unittest.TestCase):
    """I8: the candidate's hard answer rules, enforced deterministically (not only by the answer stage)."""

    def probs(self, field, value):
        return validate_answers(page(field), Answers(values={field.key: value}))

    def test_github_never(self):
        gh = F(key="gh", label="Portfolio", kind="url", required=True, selector="#gh")
        self.assertTrue(any("github" in p.lower() for p in self.probs(gh, "https://GitHub.com/alex")))
        essay = F(key="e", label="Projects", kind="textarea", required=False, selector="#e")
        self.assertTrue(self.probs(essay, "see github.com/alex for code"))
        multi = F(key="m", label="Links", kind="checkbox", required=False, selector="#m", options=["github.com/x", "None"])
        self.assertTrue(self.probs(multi, ["github.com/x"]))

    def test_linkedin_only_when_required(self):
        url = "https://www.linkedin.com/in/alex-rivera/"
        optional = F(key="li", label="LinkedIn Profile", kind="url", required=False, selector="#li")
        required = F(key="li", label="LinkedIn Profile", kind="url", required=True, selector="#li")
        self.assertTrue(any("linkedin" in p.lower() for p in self.probs(optional, url)))
        self.assertEqual(self.probs(required, url), [])
        website = F(key="w", label="Website", kind="url", required=False, selector="#w")
        self.assertTrue(self.probs(website, "linkedin.com/in/alex-rivera"))

    def test_gpa_text_must_be_below_2_5(self):
        gpa = F(key="g", label="Cumulative GPA", kind="text", required=True, selector="#g")
        self.assertEqual(self.probs(gpa, "Below 2.5"), [])
        for bad in ("3.8", "4.0", "below 2.5 or so", "2.4", "Below 3.0"):
            with self.subTest(value=bad):
                self.assertTrue(any("GPA" in p for p in self.probs(gpa, bad)))
        gp = F(key="g", label="Grade Point Average (4.0 scale)", kind="number", required=True, selector="#g")
        self.assertTrue(self.probs(gp, "4.0"))
        not_gpa = F(key="n", label="GPAS-123 project code", kind="text", required=False, selector="#n")
        self.assertEqual(self.probs(not_gpa, "3.8"), [])

    def test_gpa_note_field_may_hold_the_school_note(self):
        note = F(key="gn", label="GPA comments", kind="textarea", required=False, selector="#gn")
        self.assertEqual(self.probs(note, SCHOOL_NOTE), [])
        self.assertEqual(self.probs(note, "Below 2.5. " + SCHOOL_NOTE), [])
        self.assertTrue(self.probs(note, SCHOOL_NOTE.replace("on request", "4.0")))
        self.assertTrue(self.probs(note, SCHOOL_NOTE + " My Example Institute of Technology GPA is 3.9."))
        text = F(key="g", label="GPA", kind="text", required=True, selector="#g")
        self.assertTrue(self.probs(text, SCHOOL_NOTE))          # the note is only for a note/textarea field

    def test_gpa_band_must_lie_below_2_5(self):
        opts = ["Below 2.5", "<2.5", "2.0-2.49", "2.0 - 2.5", "2.5-2.99", "3.0+", "3.5 and above", "Prefer not to say",
                "Below 2.5 (on a 4.0 scale)"]
        band = F(key="b", label="What is your GPA?", kind="select", required=True, selector="#b", options=opts)
        for ok in ("Below 2.5", "<2.5", "2.0-2.49", "Below 2.5 (on a 4.0 scale)"):
            with self.subTest(option=ok):
                self.assertEqual(self.probs(band, ok), [])
        for bad in ("2.0 - 2.5", "2.5-2.99", "3.0+", "3.5 and above", "Prefer not to say"):
            with self.subTest(option=bad):
                self.assertTrue(any("GPA" in p for p in self.probs(band, bad)))

    def test_gpa_yes_no_is_never_auto_answered(self):
        q = F(key="q", label="Is your GPA 3.0 or higher?", kind="yesno", required=True, selector="#q")
        self.assertTrue(self.probs(q, False))

    def test_never_claim_admission_or_enrollment_at_a_school_not_yet_admitted_to(self):
        essay = F(key="e", label="Why this role?", kind="textarea", required=True, selector="#e")
        for bad in ("I was admitted to Example Institute of Technology for spring.", "As an Example Institute of Technology admit, I...", "I am enrolled at Example Institute of Technology",
                    "I am currently enrolled in EE at Example Institute of Technology"):
            with self.subTest(value=bad):
                self.assertTrue(any("Example Institute" in p for p in self.probs(essay, bad)))
        self.assertEqual(self.probs(essay, "I am on the transfer track to Example Institute of Technology for a B.S. in EE."), [])

    def test_unadmitted_school_never_the_current_school(self):
        for label in ("Current School", "Currently attending university", "University currently enrolled in",
                      "College you are attending", "Current institution"):
            school = F(key="s", label=label, kind="text", required=True, selector="#s")
            for bad in ("Example Institute of Technology", "Example Community College / Example Institute of Technology"):
                with self.subTest(label=label, value=bad):
                    self.assertTrue(self.probs(school, bad))
            self.assertEqual(self.probs(school, "Example Community College"), [])
        pick = F(key="s", label="Current university", kind="select", required=True, selector="#s",
                 options=["Example Institute of Technology", "Other"])
        self.assertTrue(self.probs(pick, "Example Institute of Technology"))
        target = F(key="t", label="Which school will you transfer to?", kind="text", required=False, selector="#t")
        self.assertEqual(self.probs(target, "Example Institute of Technology"), [])


class Surprises(unittest.TestCase):
    def test_new_required_field_after_fill(self):
        extra = F(key="new", label="Essay", kind="textarea", required=True, selector="#new")
        self.assertEqual(no_surprises(page(NAME), page(NAME)), [])
        self.assertEqual(len(no_surprises(page(NAME), page(NAME, extra))), 1)

    def test_new_optional_field_after_fill(self):
        extra = F(key="hear", label="How did you hear?", kind="text", required=False, selector="#hear")
        self.assertEqual(no_surprises(page(NAME), page(NAME, extra)), ["field appeared after filling: How did you hear?"])

    def test_kind_change_for_same_key(self):
        textarea = F(key="name", label="Full name", kind="textarea", required=True, selector='[name="name"]')
        self.assertEqual(no_surprises(page(NAME), page(textarea)), ["field kind changed after filling: Full name"])

    def test_optional_becoming_required(self):
        required_loc = F(key="loc", label="Location", kind="combobox", required=True, selector="#loc")
        self.assertEqual(no_surprises(page(LOC), page(required_loc)),
                         ["field became required after filling: Location"])

    def test_options_change_without_answers_is_flagged(self):
        changed = F(key="gpa", label="GPA", kind="select", required=True, selector="#gpa",
                    options=["Below 3.0", "3.0+"])
        self.assertEqual(no_surprises(page(SEL), page(changed)), ["options changed after filling: GPA"])

    def test_options_change_with_one_side_empty_and_no_answers_is_not_flagged(self):
        was_empty = F(key="gpa", label="GPA", kind="select", required=True, selector="#gpa", options=[])
        self.assertEqual(no_surprises(page(was_empty), page(SEL)), [])

    def test_options_change_still_offering_answer_is_fine(self):
        changed = F(key="gpa", label="GPA", kind="select", required=True, selector="#gpa",
                    options=["Below 2.0", "Other"])
        self.assertEqual(no_surprises(page(SEL), page(changed), Answers(values={"gpa": "Below 2.0"})), [])

    def test_free_typeahead_suggestions_after_filling_are_not_options(self):
        """Live Greenhouse (2026-10-15): the location box shows its township suggestions on the re-dump."""
        suggested = F(key="loc", label="Location", kind="combobox", required=False, selector="#loc",
                      options=["Springfield Township, New Jersey, United States"])
        self.assertEqual(no_surprises(page(LOC), page(suggested), Answers(values={"loc": "Springfield, NJ"})), [])
        became_select = F(key="loc", label="Location", kind="select", required=False, selector="#loc",
                          options=["Austin"])
        self.assertEqual(no_surprises(page(LOC), page(became_select), Answers(values={"loc": "Springfield, NJ"})),
                         ["field kind changed after filling: Location",
                          "options changed, answer no longer offered for: Location"])

    def test_options_change_dropping_answer_is_flagged(self):
        changed = F(key="gpa", label="GPA", kind="select", required=True, selector="#gpa",
                    options=["Below 3.0", "3.0+"])
        probs = no_surprises(page(SEL), page(changed), Answers(values={"gpa": "Below 2.0"}))
        self.assertEqual(probs, ["options changed, answer no longer offered for: GPA"])


class PreSubmit(unittest.TestCase):
    def setUp(self):
        self.kw = self._kw()

    def _kw(self, rows="", **over):
        tmp = Path(tempfile.mkdtemp())
        s = make_root(tmp, tracker_rows=rows)
        kw = dict(company="Atoms", key="atoms_ee-intern", url="https://job-boards.greenhouse.io/atoms/jobs/1",
                  evaluation=Evaluation(key="atoms_ee-intern", score=80, veto="pass"),
                  pages=[(page(NAME), Answers(values={"name": "Alex Rivera"}))],
                  tracker=Tracker(s.tracker), caps={}, deny=DenyList.load(s),
                  markers=Markers(tmp / "m"), today=date(2026, 10, 15), daily_cap=20)
        return {**kw, **over}

    def test_clear(self):
        self.assertEqual(pre_submit(**self.kw), [])

    def test_denied_company_rechecked(self):
        self.assertTrue(pre_submit(**{**self.kw, "company": "Anduril Industries"}))

    def test_flag_or_fail_veto_blocks(self):
        self.assertTrue(pre_submit(**{**self.kw, "evaluation": Evaluation(key="k", score=80, veto="flag")}))

    def test_fail_veto_blocks_with_reason(self):
        ev = Evaluation(key="k", score=80, veto="fail", veto_reason="defense work")
        self.assertIn("veto fail: defense work", pre_submit(**{**self.kw, "evaluation": ev}))

    def test_ineligible_blocks_with_reason(self):
        ev = Evaluation(key="k", score=80, veto="pass", eligible=False, ineligible_reason="needs citizenship")
        self.assertIn("ineligible: needs citizenship", pre_submit(**{**self.kw, "evaluation": ev}))

    def test_empty_pages_block(self):
        self.assertIn("no form pages validated", pre_submit(**{**self.kw, "pages": []}))
        self.assertIn("no form pages validated", pre_submit(**{**self.kw, "pages": None}))

    def test_company_cap_reached_blocks(self):
        kw = self._kw(rows=tracker_row(date="2026-10-01", company="Atoms", role="Old role", status="applied",
                                       source="https://example.com/old"))
        kw["caps"] = {"atoms": (1, None)}
        self.assertTrue(any(p.startswith("company cap") for p in pre_submit(**kw)))

    def test_daily_cap_reached_blocks(self):
        kw = self._kw(rows=tracker_row(date="2026-10-15", company="Other", role="Role X", status="applied",
                                       notes="autopilot"))
        kw["daily_cap"] = 1
        self.assertIn("daily cap 1 reached", pre_submit(**kw))

    def test_invalid_marker_key_blocks(self):
        probs = pre_submit(**{**self.kw, "key": "bad/key"})
        self.assertIn("invalid marker key: bad/key", probs)

    def test_page_with_no_fields_blocks(self):
        empty = FormPage(url="https://jobs.lever.co/x/y/apply", ats="lever", index=1, fields=[])
        probs = pre_submit(**{**self.kw, "pages": [(page(NAME), Answers(values={"name": "Alex"})),
                                                   (empty, Answers())]})
        self.assertEqual(probs, ["form page with no fields: page 1"])

    def test_empty_final_page_allowed_only_for_flagged_multi_page_forms(self):
        empty = lambda i: FormPage(url="https://x.wd5.myworkdayjobs.com/a", ats="workday", index=i, fields=[])
        named = (page(NAME), Answers(values={"name": "Alex"}))
        kw = {**self.kw, "allow_empty_final": True}
        self.assertEqual(pre_submit(**{**kw, "pages": [named, (empty(1), Answers())]}), [])
        self.assertIn("form page with no fields: page 0",
                      pre_submit(**{**kw, "pages": [(empty(0), Answers()), named]}))      # not the final page
        probs = pre_submit(**{**kw, "pages": [(empty(0), Answers())]})                    # single empty page
        self.assertIn("form page with no fields: page 0", probs)
        self.assertIn("no form page has fields", probs)
        probs = pre_submit(**{**kw, "pages": [(empty(0), Answers()), (empty(1), Answers())]})
        self.assertIn("no form page has fields", probs)
        self.assertIn("form page with no fields: page 1",
                      pre_submit(**{**self.kw, "pages": [named, (empty(1), Answers())]}))   # flag off

    def test_every_reason_is_returned(self):
        ev = Evaluation(key="k", score=80, veto="fail", veto_reason="x", eligible=False, ineligible_reason="y")
        probs = pre_submit(**{**self.kw, "evaluation": ev, "pages": []})
        self.assertEqual(len(probs), 3)

    def test_marker_blocks(self):
        self.kw["markers"].begin("atoms_ee-intern", "u")
        self.assertTrue(any("verify manually" in p for p in pre_submit(**self.kw)))

    def test_same_posting_other_url_form_in_tracker_blocks(self):
        self.kw["tracker"].upsert({"date": "2026-10-10", "company": "Atoms", "role": "Other title",
                                   "status": "applied", "source": "https://boards.greenhouse.io/atoms/jobs/1?x=1"})
        self.assertIn("already applied (same posting)", pre_submit(**self.kw))

    def test_posting_marker_blocks_other_key(self):
        self.kw["markers"].begin("atoms_other-title", "https://boards.greenhouse.io/atoms/jobs/1")
        self.assertTrue(any("verify manually" in p for p in pre_submit(**self.kw)))

    def test_duplicate_in_tracker_by_url(self):
        self.kw["tracker"].upsert({"date": "2026-10-10", "company": "Atoms", "role": "Other title",
                                   "status": "applied", "source": "https://job-boards.greenhouse.io/atoms/jobs/1"})
        self.assertTrue(any("already" in p for p in pre_submit(**self.kw)))


class CoverGuard(unittest.TestCase):
    COVER = F(key="cover", label="Cover letter", kind="file", required=True, selector="#cover")

    def test_cover_token_rejected_when_no_cover_pdf_exists(self):
        a = Answers(values={"resume": "@cv", "cover": "@cover"})
        self.assertEqual(validate_answers(page(CV, self.COVER), a), [])               # default: a cover PDF exists
        probs = validate_answers(page(CV, self.COVER), a, has_cover=False)
        self.assertEqual(len(probs), 1)
        self.assertIn("cannot upload @cover", probs[0])
        self.assertEqual(validate_answers(page(CV, self.COVER), Answers(values={"resume": "@cv"}), has_cover=False)[0][:7],
                         "missing")                                                       # required, so it parks instead


class NoCandidateRules(unittest.TestCase):
    """A profile without candidate.gpa / candidate.not_yet_admitted has no GPA or admission rule; the generic
    GitHub/LinkedIn rules stay."""

    def setUp(self):
        import json, os, tempfile
        path = Path(tempfile.mkdtemp()) / "profile.json"
        path.write_text(json.dumps({"candidate": {"name": "Pat Doe"}}), encoding="utf-8")
        old = os.environ["AUTOPILOT_PROFILE"]
        os.environ["AUTOPILOT_PROFILE"] = str(path)
        self.addCleanup(os.environ.__setitem__, "AUTOPILOT_PROFILE", old)

    def probs(self, field, value):
        return validate_answers(page(field), Answers(values={field.key: value}))

    def test_no_gpa_rule(self):
        gpa = F(key="g", label="Cumulative GPA", kind="text", required=True, selector="#g")
        self.assertEqual(self.probs(gpa, "3.8"), [])

    def test_no_admission_rule(self):
        essay = F(key="e", label="Why this role?", kind="textarea", required=True, selector="#e")
        self.assertEqual(self.probs(essay, "I was admitted to Example Institute of Technology."), [])

    def test_github_rule_stays(self):
        gh = F(key="gh", label="Portfolio", kind="url", required=True, selector="#gh")
        self.assertTrue(self.probs(gh, "https://github.com/pat"))

    def test_missing_profile_file_is_empty(self):
        from autopilot import candidate
        self.assertEqual(candidate.get(Path(tempfile.gettempdir()) / "no-such-dir" / "profile.json"), {})
