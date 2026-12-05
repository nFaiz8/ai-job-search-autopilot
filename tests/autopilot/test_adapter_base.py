import tempfile
import unittest
from pathlib import Path

from autopilot.adapters.base import Park
from autopilot.models import Answers, Candidate
from autopilot.posting import fetch_posting
from autopilot.paths import Settings
from tests.autopilot.helpers import FIXTURES, requires_playwright


class PlaceMatch(unittest.TestCase):
    def test_spellings_of_one_place_match(self):
        from autopilot.adapters.base import pick_place, place_key
        self.assertEqual(place_key("Springfield, New Jersey, United States"), place_key("springfield,  NJ, USA"))
        self.assertEqual(pick_place("Springfield, NJ", ["Njoro, Kenya", "Springfield, New Jersey, United States"]), 1)
        self.assertEqual(pick_place("Springfield, NJ, United States", ["Springfield, NJ, USA",
                                                                   "Springfield, Township of Springfield, NJ, USA"]), 0)

    def test_municipality_spellings_are_the_same_place(self):
        """Live Greenhouse (2026-10-15) offers only the township spellings for Springfield."""
        from autopilot.adapters.base import pick_place
        offered = ["Springfield Township, New Jersey, United States", "Township of Springfield, New Jersey, United States"]
        self.assertEqual(pick_place("Springfield, NJ, United States", offered), 0)
        self.assertEqual(pick_place("Springfield, NJ", offered), 0)
        self.assertIsNone(pick_place("Springfield, NJ", ["Springfield Township, New York, United States"]))

    def test_absent_or_ambiguous_places_do_not_match(self):
        from autopilot.adapters.base import pick_place
        self.assertIsNone(pick_place("Springfield", ["Springfield, NJ, USA", "Springfield, Township of Springfield, NJ, USA"]))
        self.assertIsNone(pick_place("Springfield, NJ", ["Springfield, NY, USA"]))
        self.assertIsNone(pick_place("Spring", ["Springfield, NJ, USA"]))                 # parts match whole, not prefix
        self.assertIsNone(pick_place("", ["Springfield, NJ, USA"]))


class Posting(unittest.TestCase):
    def setUp(self):
        self.s = Settings.for_root(Path(tempfile.mkdtemp()))
        self.calls = []

    def runner(self, args):
        self.calls.append(args)
        return "POSTING TEXT"

    def test_ats_boards_uses_detail_by_id(self):
        c = Candidate("Atoms", "EE Intern", "SF", "https://job-boards.greenhouse.io/atoms/jobs/1", "ats-boards",
                      "greenhouse:atoms:1")
        self.assertEqual(fetch_posting(self.s, c, self.runner), "POSTING TEXT")
        self.assertEqual(self.calls[0][1:3], ["detail", "greenhouse:atoms:1"])

    def test_simplify_greenhouse_uses_detail_by_url(self):
        c = Candidate("Mill", "EE Intern", "SF", "https://job-boards.greenhouse.io/mill/jobs/2", "simplify", "uuid")
        fetch_posting(self.s, c, self.runner)
        self.assertEqual(self.calls[0][2], "https://job-boards.greenhouse.io/mill/jobs/2")

    def test_flag_like_source_id_rejected(self):
        c = Candidate("A", "EE Intern", "SF", "https://x.com/1", "ats-boards", "--help")
        with self.assertRaises(RuntimeError):
            fetch_posting(self.s, c, self.runner)

    def test_truncation_is_marked(self):
        c = Candidate("A", "EE Intern", "SF", "https://job-boards.greenhouse.io/a/jobs/1", "simplify", "u")
        out = fetch_posting(self.s, c, lambda a: "x" * 50000)
        self.assertTrue(out.endswith("[posting truncated]"))

    def test_api_lookup_failure_falls_back_to_browser(self):
        url = "https://jobs.eu.lever.co/cirrus/0af920c1-6ecb-447f-9b22-3eda6b8d4ed8/apply"
        c = Candidate("Cirrus Logic", "Firmware Intern", "Austin", url, "simplify", "u")

        def not_found(args):
            raise RuntimeError("exited 1: Posting not found")
        seen = []
        text = fetch_posting(self.s, c, not_found, browser_text=lambda u: seen.append(u) or "EU BODY")
        self.assertTrue(text.endswith("EU BODY"))
        self.assertEqual(seen, [url.removesuffix("/apply")])          # the posting page, not the bare form
        with self.assertRaises(RuntimeError):
            fetch_posting(self.s, c, not_found)

    def test_workday_uses_browser(self):
        c = Candidate("NVIDIA", "HW Intern", "CA", "https://nvidia.wd5.myworkdayjobs.com/x", "simplify", "uuid")
        text = fetch_posting(self.s, c, self.runner, browser_text=lambda url: "BODY")
        self.assertTrue(text.endswith("BODY"))
        self.assertEqual(self.calls, [])


@requires_playwright
class BaseAdapter(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from playwright.sync_api import sync_playwright
        cls.pw = sync_playwright().start()
        cls.browser = cls.pw.chromium.launch(headless=True)

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.pw.stop()

    def setUp(self):
        from autopilot.adapters.base import Adapter
        self.page = self.browser.new_page()
        self.page.route("**/*", lambda r: r.continue_() if r.request.url.startswith("file:") else r.abort())
        self.page.goto((FIXTURES / "synthetic_form.html").as_uri())
        self.a = Adapter()
        self.a.ROOT = "#app"

    def tearDown(self):
        self.page.close()

    def test_dump(self):
        form = self.a.dump(self.page, 0)
        by = {f.key: f for f in form.fields}
        self.assertEqual(set(by), {"first", "why", "gpa", "auth", "terms", "consent", "resume", "school", "sh"})
        self.assertEqual((by["first"].label, by["first"].required, by["first"].max_length), ("First Name", True, 50))
        self.assertEqual(by["why"].kind, "textarea")
        self.assertTrue(by["why"].required)
        self.assertEqual(by["gpa"].options, ["Below 2.0", "2.0 - 2.5"])
        self.assertEqual((by["auth"].kind, by["auth"].label, by["auth"].options, by["auth"].required),
                         ("radio", "Authorized to work?", ["Yes", "No"], True))
        self.assertEqual((by["terms"].options, by["terms"].required), (["Summer", "Fall"], False))
        self.assertEqual((by["consent"].kind, by["consent"].options, by["consent"].required), ("checkbox", [], True))
        self.assertEqual(by["resume"].kind, "file")
        self.assertEqual((by["school"].kind, by["school"].label), ("combobox", "School"))
        self.assertEqual(by["school"].options, ["Example Community College", "State University", "Other"])
        self.assertEqual((by["sh"].label, by["sh"].required), ("Shadow City", True))

    def test_fill_and_submit(self):
        pdf = Path(tempfile.mkdtemp()) / "cv.pdf"
        pdf.write_bytes(b"%PDF-1.4\n")
        form = self.a.dump(self.page, 0)
        ans = Answers(values={"first": "Alex", "why": "Because", "gpa": "below 2.0", "auth": "Yes",
                              "terms": ["Summer"], "consent": True, "resume": "@cv",
                              "school": "Example Community College", "sh": "Springfield"})
        self.a.fill(self.page, form, ans, {"@cv": str(pdf), "@cover": str(pdf)})
        got = self.page.evaluate("""() => ({
          first: first.value, why: why.value, gpa: gpa.selectedOptions[0].textContent,
          auth: document.querySelector('[name=auth]:checked').value,
          terms: [...document.querySelectorAll('[name=terms]:checked')].map(e => e.value),
          consent: document.querySelector('[name=consent]').checked, resume: resume.files.length,
          school: school.value, sh: document.querySelector('x-shadow-field').shadowRoot.querySelector('#sh').value})""")
        self.assertEqual(got, {"first": "Alex", "why": "Because", "gpa": "Below 2.0", "auth": "y", "terms": ["s"],
                               "consent": True, "resume": 1, "school": "Example Community College", "sh": "Springfield"})
        self.assertFalse(self.a.confirmed(self.page))
        self.a.submit(self.page)
        self.assertTrue(self.a.confirmed(self.page))

    def test_missing_combobox_option_raises(self):
        form = self.a.dump(self.page, 0)
        school = [f for f in form.fields if f.key == "school"][0]
        school.options = ["Princeton University"]
        with self.assertRaises(Park):
            self.a.choose_combobox(self.page, school, ["Princeton University"])

    def test_blockers(self):
        self.assertEqual(self.a.blockers(self.page), [])
        self.page.evaluate("""() => { const f = document.createElement('iframe');
            f.src = 'https://www.google.com/recaptcha/api2/bframe?k=1'; f.style.width = '300px';
            f.style.height = '400px'; document.body.appendChild(f); }""")
        self.assertIn("visible CAPTCHA challenge", self.a.blockers(self.page))

    def test_mfa_label_blocks(self):
        self.page.set_content('<label for="c">Enter verification code</label><input id="c" name="otp_code">')
        self.assertIn("MFA / verification code prompt", self.a.blockers(self.page))

    def test_job_text_does_not_block(self):
        self.page.set_content("<p>We want two-factor authentication experience and a security code review.</p>")
        self.assertEqual(self.a.blockers(self.page), [])

    def test_recaptcha_badge_vs_v2(self):
        self.page.set_content('<div class="grecaptcha-badge"><iframe style="width:256px;height:60px" '
                              'src="https://www.google.com/recaptcha/enterprise/anchor?size=invisible"></iframe></div>')
        self.assertEqual(self.a.blockers(self.page), [])
        self.page.set_content('<iframe style="width:304px;height:78px" '
                              'src="https://www.google.com/recaptcha/api2/anchor?k=1"></iframe>')
        self.assertIn("visible reCAPTCHA checkbox", self.a.blockers(self.page))

    def test_turnstile_and_cloudflare(self):
        self.page.set_content('<iframe style="width:300px;height:65px" src="https://challenges.cloudflare.com/x"></iframe>')
        self.assertIn("visible Turnstile challenge", self.a.blockers(self.page))
        self.page.set_content("<h1>Just a moment...</h1>")
        self.assertIn("Cloudflare interstitial", self.a.blockers(self.page))

    def _fill(self, key, value, options=None):
        form = self.a.dump(self.page, 0)
        if options is not None:
            [f for f in form.fields if f.key == key][0].options = options
        self.a.fill(self.page, form, Answers(values={key: value}), {})

    def test_absent_options_park(self):
        for key, val in (("gpa", "3.5"), ("auth", "Maybe"), ("school", "Princeton University")):
            with self.assertRaises(Park):
                self._fill(key, val)

    def test_combobox_without_options_needs_exact(self):
        with self.assertRaises(Park):
            self._fill("school", "Example", options=[])
        self._fill("school", "Other", options=[])
        self.assertEqual(self.page.input_value("#school"), "Other")

    def test_yes_never_selects_longer_option(self):
        self.page.set_content('<form id="app"><fieldset><legend>Sponsor?</legend>'
                              '<label><input type="radio" name="s" value="a"> Yes, I will require sponsorship</label>'
                              '<label><input type="radio" name="s" value="b"> No</label></fieldset></form>')
        with self.assertRaises(Park):
            self._fill("s", "Yes")
        self.assertEqual(self.page.evaluate("document.querySelectorAll('[name=s]:checked').length"), 0)
        self.page.set_content('<form id="app"><fieldset><legend>Sponsor?</legend>'
                              '<label><input type="radio" name="s" value="a"> Yes, I will require sponsorship</label>'
                              '<label><input type="radio" name="s" value="b"> Yes</label></fieldset></form>')
        self._fill("s", "Yes")
        self.assertEqual(self.page.evaluate("document.querySelector('[name=s]:checked').value"), "b")

    def test_reverting_input_parks(self):
        self.page.set_content('<form id="app"><label for="rv">Rv</label>'
                              '<input id="rv" oninput="setTimeout(() => this.value = \'\', 0)"></form>')
        with self.assertRaises(Park):
            self._fill("rv", "hello")

    def test_banner_with_form_still_visible_is_not_confirmed(self):
        self.page.set_content('<div>Thank you for applying!</div><form id="app"><button type="submit">Submit</button></form>')
        self.assertFalse(self.a.confirmed(self.page))
        self.page.evaluate("document.getElementById('app').hidden = true")
        self.assertTrue(self.a.confirmed(self.page))

    def test_confirm_text_is_anchored(self):
        self.assertIsNone(self.a.CONFIRM_TEXT.search("Any application received after May is void"))
        self.assertTrue(self.a.CONFIRM_TEXT.search("Application received."))

    # ---- fix round 2 ------------------------------------------------
    def _page(self, html, key, value, adapter=None):
        self.page.set_content(f'<form id="app">{html}</form>')
        a = adapter or self.a
        form = a.dump(self.page, 0)
        a.fill(self.page, form, Answers(values={key: value}), {})

    def test_cloudflare_needs_real_challenge(self):
        self.page.set_content('<title>Apply</title><form id="app"><label for="x">Just a moment, tell us about yourself</label>'
                              '<input id="x"><button type="submit">Submit</button></form>')
        self.assertEqual(self.a.blockers(self.page), [])
        self.page.set_content("<title>Just a moment...</title><p>hi</p>")
        self.assertIn("Cloudflare interstitial", self.a.blockers(self.page))

    def test_phone_mask_and_number_and_date(self):
        mask = ('<label for="ph">Phone</label><input id="ph" type="tel" oninput="const d=this.value.replace(/\\D/g,\'\');'
                'if (d.length==10) this.value=\'(\'+d.slice(0,3)+\') \'+d.slice(3,6)+\'-\'+d.slice(6)">')
        self._page(mask, "ph", "5550100123")
        self.assertEqual(self.page.input_value("#ph"), "(555) 010-0123")
        self._page('<label for="n">GPA</label><input id="n" type="number" step="0.01">', "n", "3.50")
        self._page('<label for="d">Start</label><input id="d" type="date">', "d", "2027-06-01")
        self._page('<label for="t">Start</label><input id="t" oninput="this.value=this.value.replace(/(\\d{4})-(\\d\\d)-(\\d\\d)/,\'$2/$3/$1\')">',
                   "t", "2027-06-01")
        from autopilot.adapters.base import text_matches
        self.assertFalse(text_matches("tel", "5550100123", "(555) 010-0124"))
        self.assertFalse(text_matches("text", "2027-06-01", "2027-06-02"))

    def test_combobox_partial_display_parks(self):
        class Partial(type(self.a)):
            def combobox_value(self, page, f):
                return "Oth"
        a = Partial()
        a.ROOT = "#app"
        with self.assertRaises(Park):
            a.fill(self.page, a.dump(self.page, 0), Answers(values={"school": "Other"}), {})

    def test_combobox_hook_is_used(self):
        class Hook(type(self.a)):
            def combobox_value(self, page, f):
                return "Selected: Other"
        a = Hook()
        a.ROOT = "#app"
        a.fill(self.page, a.dump(self.page, 0), Answers(values={"school": "Other"}), {})

    def test_mfa_label_needs_code_control(self):
        self.page.set_content('<label for="q">Do you have two-factor authentication experience?</label><textarea id="q"></textarea>')
        self.assertEqual(self.a.blockers(self.page), [])

    def test_readback_park_select(self):
        with self.assertRaises(Park):
            self._page('<label for="g">G</label><select id="g" onchange="this.selectedIndex=0">'
                       '<option value="">Select</option><option>A</option></select>', "g", "A")

    def test_readback_park_multiselect(self):
        with self.assertRaises(Park):
            self._page('<label for="m">M</label><select id="m" multiple onchange="[...this.options].forEach(o => o.selected = false)">'
                       '<option>A</option><option>B</option></select>', "m", ["A"])

    def test_readback_park_radio(self):
        with self.assertRaises(Park):
            self._page('<fieldset><legend>Q</legend>'
                       '<label><input type="radio" name="r" value="1" onclick="setTimeout(() => this.checked = false, 0)"> Yes</label>'
                       '<label><input type="radio" name="r" value="2"> No</label></fieldset>', "r", "Yes")

    def test_readback_park_boolean(self):
        class NoBool(type(self.a)):
            def set_boolean(self, page, f, value):
                return None
        with self.assertRaises(Park):
            self._page('<label><input type="checkbox" name="c"> I agree</label>', "c", True, NoBool())

    def test_readback_park_file(self):
        pdf = Path(tempfile.mkdtemp()) / "cv.pdf"
        pdf.write_bytes(b"%PDF-1.4\n")
        self.page.set_content('<form id="app"><input id="f" type="file" onchange="this.value=\'\'"></form>')
        form = self.a.dump(self.page, 0)
        with self.assertRaises(Park):
            self.a.fill(self.page, form, Answers(values={"f": "@cv"}), {"@cv": str(pdf)})

    def test_unmatched_list_element_parks(self):
        with self.assertRaises(Park):
            self._page('<label for="m">M</label><select id="m" multiple><option>A</option><option>B</option></select>',
                       "m", ["A", "Z"])
        self.page.goto((FIXTURES / "synthetic_form.html").as_uri())
        with self.assertRaises(Park):
            self._fill("terms", ["Summer", "Winter"])

    def test_hcaptcha_challenge_blocks(self):
        self.page.set_content('<iframe style="width:300px;height:400px" '
                              'src="https://newassets.hcaptcha.com/captcha/v1/x/hcaptcha.html#frame=challenge"></iframe>')
        self.assertIn("visible CAPTCHA challenge", self.a.blockers(self.page))

    def test_quoted_id_selector_works(self):
        self.page.set_content('<form id="app"><label for="a&quot;b[1]">Odd</label><input id="a&quot;b[1]"></form>')
        form = self.a.dump(self.page, 0)
        self.assertEqual(self.page.locator(form.fields[0].selector).count(), 1)
        self.a.fill(self.page, form, Answers(values={'a"b[1]': "hi"}), {})

    def test_group_selector_ignores_hidden_same_name(self):
        self.page.set_content('<form id="app"><input type="hidden" name="t" value="x"><fieldset><legend>T</legend>'
                              '<label><input type="checkbox" name="t" value="s"> Summer</label>'
                              '<label><input type="checkbox" name="t" value="f"> Fall</label></fieldset></form>')
        form = self.a.dump(self.page, 0)
        self.assertEqual(self.page.locator(form.fields[0].selector).count(), 2)
        self.a.fill(self.page, form, Answers(values={"t": ["Summer"]}), {})
        self.assertEqual(self.page.evaluate("document.querySelectorAll('[name=t]:checked').length"), 1)


class OpenAndKinds(unittest.TestCase):
    """Pure (no browser): base open() and fill() edge behaviour."""

    def test_page_load_timeout_is_transient_other_errors_propagate(self):
        from autopilot.adapters.base import Adapter, Transient

        class Page:
            def __init__(self, exc):
                self.exc = exc

            def goto(self, *a, **k):
                raise self.exc

            def wait_for_timeout(self, ms):
                pass

        class TimeoutError_(Exception):
            pass
        TimeoutError_.__name__ = "TimeoutError"          # playwright.sync_api.TimeoutError's name
        with self.assertRaises(Transient):
            Adapter().open(Page(TimeoutError_("Timeout 20000ms exceeded")), "https://x/y")
        with self.assertRaises(ValueError):
            Adapter().open(Page(ValueError("bad url")), "https://x/y")

    def test_base_fill_refuses_yesno_it_cannot_drive(self):
        from autopilot.adapters.base import Adapter
        from autopilot.models import Field, FormPage
        f = Field(key="q", label="Sponsorship?", kind="yesno", required=True, selector="#q")

        class Page:
            def locator(self, sel):
                return self
        with self.assertRaisesRegex(Park, "no yes/no driver"):
            Adapter().fill(Page(), FormPage(url="u", ats="base", index=0, fields=[f]), Answers(values={"q": False}), {})

    def test_only_workday_allows_an_empty_final_page(self):
        from autopilot.adapters import get_adapter
        self.assertTrue(get_adapter("workday").final_page_may_be_empty)
        for ats in ("greenhouse", "lever", "ashby", "smartrecruiters"):
            self.assertFalse(get_adapter(ats).final_page_may_be_empty, ats)


class CoverUploads(unittest.TestCase):
    """No cover letter drafted (2026-11-16): "@cover" must be impossible to upload."""

    def setUp(self):
        from autopilot.models import Field
        self.root = Path(tempfile.mkdtemp())
        (self.root / "cv.pdf").write_bytes(b"%PDF-1.4 x")
        self.field = Field(key="cover", label="Cover letter", kind="file", required=True, selector="#c")

    def test_files_for_omits_cover_without_a_cover_pdf(self):
        from autopilot.adapters.base import files_for
        got = files_for(self.root, {"cv_pdf": "cv.pdf", "cover_pdf": None}, lambda p: "alex.rivera@example.com")
        self.assertEqual(list(got), ["@cv"])
        got = files_for(self.root, {"cv_pdf": "cv.pdf"}, lambda p: "alex.rivera@example.com")
        self.assertEqual(list(got), ["@cv"])

    def test_fill_parks_instead_of_uploading_nothing(self):
        from types import SimpleNamespace
        from autopilot.adapters.base import Adapter
        form = SimpleNamespace(fields=[self.field])
        with self.assertRaises(Park) as cm:
            Adapter.fill(None, None, form, Answers(values={"cover": "@cover"}), {"@cv": "x"})
        self.assertIn("no file to upload", str(cm.exception))
