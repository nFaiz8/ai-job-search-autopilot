"""Search-as-you-type selects (Greenhouse School): detection from the real captured markup, and the fill chain."""
import unittest

from autopilot.adapters.base import DUMP_JS, Adapter, Park
from autopilot.adapters.greenhouse import Greenhouse
from autopilot.guards import no_surprises, validate_answers
from autopilot.models import Answers, Field, FormPage
from tests.autopilot.helpers import FIXTURES, requires_playwright

SCHOOL = Field(key="school--0", label="School", kind="combobox", required=True, selector='[id="school--0"]',
               searchable=True)

# A react-select-like async search: typing filters ALL, shows at most 100, role=option items, chosen value in
# .select__single-value inside .select__control.
PAGE = """<form id="application-form"><div class="select__control"><div class="select__value-container">
<input id="school--0" role="combobox" type="text" autocomplete="off"></div></div><div id="menu"></div>
<div id="extra"></div></form>
<script>
const ALL = %s;
const inp = document.getElementById('school--0'), menu = document.getElementById('menu');
function show(q) {
  const hits = ALL.filter(s => s.toLowerCase().includes(q.toLowerCase())).slice(0, 100);
  menu.innerHTML = hits.length ? hits.map(s => '<div role="option">' + s + '</div>').join('') : '<div>No options</div>';
}
inp.addEventListener('click', () => show(inp.value));
inp.addEventListener('input', () => setTimeout(() => show(inp.value), 200));
menu.addEventListener('click', e => { const o = e.target.closest('[role=option]'); if (!o) return;
  const c = document.querySelector('.select__value-container');
  inp.value = ''; menu.innerHTML = '';
  const d = document.createElement('div'); d.className = 'select__single-value'; d.textContent = o.textContent; c.prepend(d);
  if (o.textContent === 'Other') document.getElementById('extra').innerHTML =
    '<label for="os">Other school</label><input id="os" type="text">'; });
</script>"""


def page_html(schools):
    import json
    return PAGE % json.dumps(schools)


def fill(page, a, value):
    form = FormPage(url="x", ats="greenhouse", index=0, fields=[SCHOOL])
    a.fill(page, form, Answers(values={"school--0": value}, unknown=[]), {})


class Pure(unittest.TestCase):
    def test_match_prefers_exact_ignoring_case_and_punctuation(self):
        m = Adapter.match_search_option
        self.assertEqual(m(["Example Community College", "Example"], "example community college"), 0)
        self.assertEqual(m(["State University - Main Campus"], "State University-Main Campus"), 0)

    def test_match_unique_contains_only(self):
        m = Adapter.match_search_option
        self.assertEqual(m(["State University-Main Campus (NJ)"], "State University-Main Campus"), 0)
        self.assertIsNone(m(["State University-Camden", "State University-Newark"], "State University"))
        self.assertIsNone(m(["State University-Camden"], "State", "main campus"))
        self.assertIsNone(m(["Example Community College of Art"] * 2, "Example Community College"))

    def test_chain_for_school_and_plain_value_otherwise(self):
        chain = Adapter.search_chain(SCHOOL, "Example Community College")
        self.assertEqual(chain[0][0], "Example Community College")
        self.assertEqual(chain[-1][0], "Other")
        self.assertEqual(Adapter.search_chain(SCHOOL, "State University")[0][0], "Example Community College")
        self.assertEqual(Adapter.search_chain(SCHOOL, "MIT"), [("MIT", None)])
        other = Field(key="k", label="Favorite color", kind="combobox", required=True, selector="x", searchable=True)
        self.assertEqual(Adapter.search_chain(other, "Example Community College"),
                         [("Example Community College", None)])

    def test_validation_accepts_a_value_for_a_searchable_field(self):
        form = FormPage(url="x", ats="greenhouse", index=0, fields=[SCHOOL])
        ok = Answers(values={"school--0": "Example Community College"}, unknown=[])
        self.assertEqual(validate_answers(form, ok), [])
        bad = Answers(values={"school--0": 5}, unknown=[])
        self.assertTrue(validate_answers(form, bad))

    def test_no_surprises_ignores_searchable_option_churn(self):
        after = Field(**{**SCHOOL.to_dict(), "options": ["Example Community College"]})
        before = FormPage(url="x", ats="g", index=0, fields=[SCHOOL])
        self.assertEqual(no_surprises(before, FormPage(url="x", ats="g", index=0, fields=[after])), [])

    def test_field_roundtrips_searchable(self):
        self.assertTrue(Field.from_dict(SCHOOL.to_dict()).searchable)


@requires_playwright
class Dom(unittest.TestCase):
    def setUp(self):
        from playwright.sync_api import sync_playwright
        self.pw = sync_playwright().start()
        self.browser = self.pw.chromium.launch(headless=True)
        self.page = self.browser.new_page()

    def tearDown(self):
        self.browser.close()
        self.pw.stop()

    def test_real_captured_school_field_is_marked_searchable(self):
        """Parallel Systems / HP IQ School (2026-11-16): a react-select combobox whose list stops at 100."""
        self.page.set_content((FIXTURES / "greenhouse_school.html").read_text())
        a = Greenhouse()
        a.discover_options = lambda page, f: [f"School {i:03d}" for i in range(100)] if f.key == "school--0" else []
        a.schema_fetcher = lambda u: {}
        raw = self.page.evaluate(DUMP_JS, a.ROOT)
        fields = Adapter.augment(a, self.page, [Field.from_dict(f) for f in raw])
        by = {f.key: f for f in fields}
        self.assertTrue(by["school--0"].searchable)
        self.assertEqual(by["school--0"].options, [])
        self.assertEqual(by["school--0"].label, "School")

    def test_short_list_is_not_searchable(self):
        self.page.set_content((FIXTURES / "greenhouse_school.html").read_text())
        a = Greenhouse()
        a.discover_options = lambda page, f: ["A", "B"]
        raw = self.page.evaluate(DUMP_JS, a.ROOT)
        fields = Adapter.augment(a, self.page, [Field.from_dict(f) for f in raw])
        self.assertFalse(fields[0].searchable)
        self.assertEqual(fields[0].options, ["A", "B"])

    def _fill(self, schools, value="Example Community College"):
        self.page.set_content(page_html(schools))
        a = Greenhouse()
        fill(self.page, a, value)
        return a

    def test_picks_current_school_beyond_the_first_page(self):
        schools = [f"Aa School {i:03d}" for i in range(150)] + ["Example Community College", "Example Academy"]
        a = self._fill(schools)
        self.assertEqual(a.chosen["school--0"], "Example Community College")

    def test_falls_back_to_former_school_main_campus(self):
        a = self._fill(["State University-Camden", "State University - Main Campus", "State University"])
        self.assertEqual(a.chosen["school--0"], "State University - Main Campus")

    def test_falls_back_to_plain_former_school(self):
        a = self._fill(["State University-Camden", "State University", "Mit"], "State University")
        self.assertEqual(a.chosen["school--0"], "State University")

    def test_other_then_free_text(self):
        a = self._fill(["Aalto University", "Other"])
        self.assertEqual(a.chosen["school--0"], "Other")
        self.assertEqual(self.page.input_value("#os"), "Example Community College")

    def test_nothing_matching_parks_and_never_picks_an_unrelated_school(self):
        self.page.set_content(page_html(["Aalto University", "Example Academy of Hair"]))
        with self.assertRaisesRegex(Park, "none of"):
            fill(self.page, Greenhouse(), "Example Community College")
        self.assertEqual(self.page.locator(".select__single-value").count(), 0)

    def test_other_without_free_text_field_parks(self):
        self.page.set_content(page_html(["Other"]).replace("'<label for=\"os\">Other school</label><input id=\"os\" type=\"text\">'", "''"))
        with self.assertRaisesRegex(Park, "free-text"):
            fill(self.page, Greenhouse(), "Example Community College")



class Revealed(unittest.TestCase):
    """Greenhouse self-ID: Race appears after Hispanic/Latino; multi-select lists hide chosen options; the Resume/CV
    input is swapped for a chip after upload; the School search's "Other" shows a free-text box."""

    def test_selected_option_vanishing_from_a_multi_select_list_is_not_a_surprise(self):
        opts = ["Man", "Woman", "I prefer to self-describe", "I don't wish to answer"]
        mk = lambda o: FormPage(url="x", ats="g", index=0, fields=[Field(
            key="g1", label="Gender identity", kind="combobox", required=False, selector="#g1", options=o)])
        ans = Answers(values={"g1": "Man"}, unknown=[])
        self.assertEqual(no_surprises(mk(opts), mk(opts[1:]), answers=ans), [])
        # a genuinely different list still parks
        self.assertTrue(no_surprises(mk(opts), mk(["Cat", "Dog"]), answers=ans))
        self.assertTrue(no_surprises(mk(opts), mk(opts[2:]), answers=ans))      # lost an option that was NOT chosen

    def test_race_answer_is_the_profile_race_only(self):
        from unittest import mock
        from autopilot.pipeline import _race_answer
        f = lambda o, m=False: Field(key="race", label="Please identify your race", kind="combobox", required=False,
                                     selector="#race", options=o, multiple=m)
        self.assertEqual(_race_answer(f(["Asian", "White (Not Hispanic or Latino)", "Black"])),
                         "White (Not Hispanic or Latino)")
        self.assertEqual(_race_answer(f(["White"], True)), ["White"])
        self.assertIsNone(_race_answer(f(["Asian", "Black"])))
        self.assertIsNone(_race_answer(f(["Decline To Self Identify"])))
        with mock.patch("autopilot.candidate.race", return_value="asian"):
            self.assertEqual(_race_answer(f(["White", "Asian"])), "Asian")
            self.assertIsNone(_race_answer(f(["Asian or Pacific Islander", "White"])))
        with mock.patch("autopilot.candidate.race", return_value=""):
            self.assertIsNone(_race_answer(f(["White", "Asian"])))        # no eeo.race: never answered

    def test_settle_revealed_fills_race_and_exempts_other_school_box(self):
        from autopilot.pipeline import _settle_revealed, _without_exempt
        base = Field(key="hispanic_ethnicity", label="Are you Hispanic/Latino?", kind="combobox", required=False,
                     selector="#h", options=["Yes", "No"])
        race = Field(key="race", label="Please identify your race", kind="combobox", required=False,
                     selector="#race", options=["Asian", "White"])  # persona race: White
        other = Field(key="os", label="Other school", kind="text", required=False, selector="#os")
        form = FormPage(url="x", ats="g", index=0, fields=[base, SCHOOL])
        after = FormPage(url="x", ats="g", index=0, fields=[base, SCHOOL, race, other])

        class A:
            chosen = {"school--0": "Other"}
            filled = None
            def dump(self, page, idx): return after
            def fill(self, page, f, a, files): A.filled = dict(a.values)
        ans = Answers(values={"hispanic_ethnicity": "No", "school--0": "Example Community College"}, unknown=[])
        f2, a2, aft = _settle_revealed(A(), None, 0, form, ans, {})
        self.assertEqual(A.filled, {"race": "White"})
        self.assertEqual(a2.values["race"], "White")
        self.assertEqual(no_surprises(f2, aft, answers=a2), [])
        A.chosen = {}                                    # no "Other": the free-text box is a surprise again
        self.assertTrue(no_surprises(f2, _without_exempt(A(), f2, after), answers=a2))

    def test_unrevealed_unknown_field_still_parks(self):
        from autopilot.pipeline import _settle_revealed
        form = FormPage(url="x", ats="g", index=0, fields=[SCHOOL])
        extra = Field(key="z", label="Favorite color", kind="text", required=False, selector="#z")
        after = FormPage(url="x", ats="g", index=0, fields=[SCHOOL, extra])

        class A:
            def dump(self, page, idx): return after
        f2, a2, aft = _settle_revealed(A(), None, 0, form, Answers(), {})
        self.assertTrue(no_surprises(f2, aft, answers=a2))


@requires_playwright
class UploadChip(unittest.TestCase):
    def test_resume_group_without_input_is_still_a_file_field(self):
        """Live 2026-11-16 (Varda, Lightmatter, Muon, Astranis): after the upload the React form shows a chip instead
        of the file input; the re-dump then lost the required Resume/CV question."""
        from playwright.sync_api import sync_playwright
        html = """<form id="application-form"><div role="group" aria-labelledby="upload-label-resume" aria-required="true">
          <div id="upload-label-resume" class="label">Resume/CV<span class="required">*</span></div>
          <div class="chip">Alex Rivera Resume.pdf <button type="button">x</button></div></div></form>"""
        api = {"questions": [{"label": "Resume/CV", "required": True, "fields": [{"name": "resume", "type": "input_file"}]}]}
        with sync_playwright() as p:
            b = p.chromium.launch(headless=True)
            page = b.new_page()
            page.set_content(html)
            a = Greenhouse()
            a.schema_fetcher = lambda u: api
            page.evaluate("() => 0")
            from autopilot.adapters import greenhouse
            greenhouse_api, greenhouse.api_url = greenhouse.api_url, lambda u: "x"
            try:
                form = a.dump(page, 0)
            finally:
                greenhouse.api_url = greenhouse_api
            b.close()
        by = {f.key: f for f in form.fields}
        self.assertEqual(by["resume"].kind, "file")
        self.assertTrue(by["resume"].required)
        self.assertEqual(by["resume"].label, "Resume/CV")


if __name__ == "__main__":
    unittest.main()
