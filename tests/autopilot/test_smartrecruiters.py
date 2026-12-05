"""SmartRecruiters adapter tests.

IMPORTANT: smartrecruiters_form.html is a SYNTHETIC stand-in for the oneclick-ui guest form (hand-written, declarative
shadow roots), because SmartRecruiters' anti-bot page blocked the real capture on 2026-10-14. Passing these tests proves
the adapter's logic, not its fit to the real SmartRecruiters DOM. Replace the fixture with a real capture at rollout.
"""
import re
import unittest

from tests.autopilot.helpers import FIXTURES, requires_playwright

HTML = (FIXTURES / "smartrecruiters_form.html").read_text()
FORM_URL = "https://jobs.smartrecruiters.com/oneclick-ui/company/x/publication/y"
POSTING_URL = "https://jobs.smartrecruiters.com/Acme/123-intern"
ANTIBOT = ("<html><body><h1>SmartRecruiters</h1><p>Access is temporarily restricted</p>"
           "<p>We detected unusual activity from your device or network.</p></body></html>")

# Test-only step switching (the fixture itself carries no script). mode: advance | stuck | invalid
STEP_SCRIPT = """<script>
document.addEventListener('click', e => {
  const b = e.composedPath()[0];
  if (!b || b.tagName !== 'BUTTON') return;
  const root = document.querySelector('spl-app').shadowRoot;
  const s1 = root.querySelector('#step1'), s2 = root.querySelector('#step2');
  const t = b.textContent.trim();
  if (t === 'Next') {
    if (MODE === 'advance') { s1.hidden = true; s2.hidden = false; }
    if (MODE === 'invalid') s1.insertAdjacentHTML('beforeend', '<p role="alert">First name is required</p>');
  }
  if (t === 'Back') { s1.hidden = false; s2.hidden = true; }
});
</script>"""


def page_html(mode="advance"):
    return HTML.replace("</body>", STEP_SCRIPT.replace("MODE", repr(mode)) + "</body>")


def hermetic(page, routes: dict):
    """Fulfill only the listed URLs; abort every other request."""
    def handler(route):
        body = routes.get(route.request.url)
        if body is None:
            route.abort()
        else:
            route.fulfill(body=body, content_type="text/html")
    page.route("**/*", handler)


class PwCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from playwright.sync_api import sync_playwright
        cls.pw = sync_playwright().start()
        cls.browser = cls.pw.chromium.launch(headless=True)

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.pw.stop()

    def adapter(self, **attrs):
        from autopilot.adapters.smartrecruiters import SmartRecruiters
        a = SmartRecruiters()
        a.discover_options = lambda page, f: []
        for k, v in attrs.items():
            setattr(a, k, v)
        return a

    def form_page(self, mode="advance"):
        page = self.browser.new_page()
        hermetic(page, {FORM_URL: page_html(mode)})
        page.goto(FORM_URL)
        return page


@requires_playwright
class SyntheticFixtureDom(PwCase):
    """Dump of the SYNTHETIC stand-in fixture."""

    def test_dump_fixture(self):
        page = self.form_page()
        form = self.adapter().dump(page, 0)
        counts = {f.key: (page.locator(f.selector).count(), max(1, len(f.options)) if f.kind in ('radio', 'checkbox') else 1)
                  for f in form.fields}
        page.close()
        labels = " | ".join(f.label for f in form.fields)
        for want in (r"first name", r"last name", r"e-?mail"):
            self.assertTrue(re.search(want, labels, re.I), f"{want} not in {labels}")
        self.assertTrue(any(f.kind == "file" for f in form.fields))
        for key, (n, want_n) in counts.items():       # a radio/checkbox group selector matches one element per option
            self.assertEqual(n, want_n, f"selector for {key} must match exactly the element(s) it describes")

    def test_required_flags_and_kinds(self):
        page = self.form_page()
        form = self.adapter().dump(page, 0)
        page.close()
        by = {f.label: f for f in form.fields}
        for name in ("First name", "Last name", "Email", "Resume", "Work authorization", "Are you willing to relocate?"):
            self.assertTrue(by[name].required, name)
        self.assertFalse(by["Phone number"].required)
        self.assertEqual(by["Resume"].kind, "file")
        self.assertEqual(by["Work authorization"].kind, "select")
        self.assertEqual(by["Are you willing to relocate?"].kind, "radio")
        self.assertEqual(by["Are you willing to relocate?"].options, ["Yes", "No"])
        self.assertNotIn("Why are you interested", " ".join(by), "step 2 is hidden on step 1")
        self.assertFalse(form.final)

    def test_is_final_ignores_submit_resume(self):
        page = self.form_page()
        a = self.adapter()
        self.assertFalse(a.is_final(page))      # step 1 holds a "Submit resume" button and a Next button
        page.close()

    def test_is_final_exact_names(self):
        a = self.adapter()
        page = self.browser.new_page()
        for html, want in (("<button>Submit</button>", True), ("<button> Submit application </button>", True),
                           ("<button>Submit resume</button>", False), ("<button>Resubmit</button>", False),
                           ("<button>Submit and continue</button>", False), ("<button>Next</button>", False)):
            page.set_content(html)
            self.assertEqual(a.is_final(page), want, html)
        page.close()

    def test_next_advances_to_final_step(self):
        page = self.form_page("advance")
        a = self.adapter()
        a.next_page(page)
        form = a.dump(page, 1)
        page.close()
        self.assertEqual([f.label for f in form.fields], ["Why are you interested in this role?"])
        self.assertTrue(form.final)

    def test_next_parks_when_step_does_not_change(self):
        from autopilot.adapters.base import Park
        page = self.form_page("stuck")
        with self.assertRaisesRegex(Park, "step did not advance"):
            self.adapter(STEP_TIMEOUT_MS=1500).next_page(page)
        page.close()

    def test_next_parks_on_validation_error(self):
        from autopilot.adapters.base import Park
        page = self.form_page("invalid")
        with self.assertRaisesRegex(Park, "validation error.*First name is required"):
            self.adapter().next_page(page)
        page.close()

    def test_next_parks_without_button(self):
        from autopilot.adapters.base import Park
        page = self.browser.new_page()
        page.set_content("<p>nothing</p>")
        with self.assertRaisesRegex(Park, "next button not found"):
            self.adapter().next_page(page)
        page.close()


@requires_playwright
class Unlocated(PwCase):
    def dump_html(self, html):
        page = self.browser.new_page()
        page.set_content(html)
        try:
            return self.adapter().dump(page, 0)
        finally:
            page.close()

    def test_required_custom_widget_parks(self):
        from autopilot.adapters.base import Park
        with self.assertRaisesRegex(Park, "required field not driveable: Citizenship"):
            self.dump_html('<div role="combobox" aria-required="true" aria-label="Citizenship" tabindex="0">pick</div>')

    def test_required_hidden_control_in_visible_parent_parks(self):
        from autopilot.adapters.base import Park
        with self.assertRaisesRegex(Park, "required field not driveable"):
            self.dump_html('<label>Agree <input type="checkbox" name="agree" required '
                           'style="position:absolute;width:0;height:0;opacity:0;display:none"></label>')

    def test_required_in_hidden_step_does_not_park(self):
        form = self.dump_html('<section hidden><textarea required name="later"></textarea></section>'
                              '<input name="a" required>')
        self.assertEqual([f.key for f in form.fields], ["a"])


@requires_playwright
class Confirmation(PwCase):
    def test_banner_beside_visible_form_is_not_confirmation(self):
        page = self.form_page("advance")
        a = self.adapter()
        a.next_page(page)
        page.evaluate("document.body.insertAdjacentHTML('beforeend', '<p>Thank you for applying!</p>')")
        self.assertTrue(a.is_final(page))
        self.assertFalse(a.confirmed(page))
        page.close()

    def test_text_with_form_gone_is_confirmation(self):
        page = self.browser.new_page()
        page.set_content("<h1>Thank you for applying</h1><p>Your application has been submitted.</p>")
        self.assertTrue(self.adapter().confirmed(page))
        page.close()

    def test_unrelated_page_is_not_confirmation(self):
        page = self.browser.new_page()
        page.set_content("<h1>Apply</h1>")
        self.assertFalse(self.adapter().confirmed(page))
        page.close()


@requires_playwright
class AntiBotAndOpen(PwCase):
    def test_blockers_flags_antibot_text(self):
        page = self.browser.new_page()
        page.set_content(ANTIBOT)
        self.assertIn("smartrecruiters anti-bot restriction", self.adapter().blockers(page))
        page.close()

    def test_blockers_clean_on_form(self):
        page = self.form_page()
        self.assertNotIn("smartrecruiters anti-bot restriction", self.adapter().blockers(page))
        page.close()

    def test_open_parks_on_antibot_after_navigation(self):
        from autopilot.adapters.base import Park
        page = self.browser.new_page()
        hermetic(page, {POSTING_URL: ANTIBOT})
        with self.assertRaisesRegex(Park, "smartrecruiters anti-bot restriction"):
            self.adapter().open(page, POSTING_URL)
        page.close()

    def test_open_parks_on_antibot_after_apply_click(self):
        from autopilot.adapters.base import Park
        page = self.browser.new_page()
        posting = f'<html><body><h1>Intern</h1><a href="{FORM_URL}">I\'m interested</a></body></html>'
        hermetic(page, {POSTING_URL: posting, FORM_URL: ANTIBOT})
        with self.assertRaisesRegex(Park, "smartrecruiters anti-bot restriction"):
            self.adapter().open(page, POSTING_URL)
        page.close()

    def test_open_clicks_apply_and_reaches_form(self):
        page = self.browser.new_page()
        posting = f'<html><body><h1>Intern</h1><a href="{FORM_URL}">I\'m interested</a></body></html>'
        hermetic(page, {POSTING_URL: posting, FORM_URL: page_html()})
        a = self.adapter()
        a.open(page, POSTING_URL)
        self.assertIn("oneclick-ui", page.url)
        self.assertTrue(any(f.kind == "file" for f in a.dump(page, 0).fields))
        page.close()

    def test_open_parks_when_apply_button_missing(self):
        from autopilot.adapters.base import Park
        page = self.browser.new_page()
        hermetic(page, {POSTING_URL: "<html><body><h1>Intern</h1></body></html>"})
        with self.assertRaisesRegex(Park, "apply button not found"):
            self.adapter().open(page, POSTING_URL)
        page.close()

    def test_open_parks_when_oneclick_never_loads(self):
        from autopilot.adapters.base import Park
        page = self.browser.new_page()
        posting = "<html><body><a href=\"#nowhere\">I'm interested</a></body></html>"
        hermetic(page, {POSTING_URL: posting})
        from autopilot.adapters.base import Transient
        with self.assertRaisesRegex(Transient, "oneclick-ui did not load"):
            self.adapter(LOAD_TIMEOUT_MS=1500).open(page, POSTING_URL)
        page.close()

    def test_open_parks_when_form_never_renders(self):
        from autopilot.adapters.base import Park
        page = self.browser.new_page()
        hermetic(page, {FORM_URL: "<html><body><p>loading</p></body></html>"})
        from autopilot.adapters.base import Transient
        with self.assertRaisesRegex(Transient, "form did not render"):
            self.adapter(RENDER_TIMEOUT_MS=1500).open(page, FORM_URL)
        page.close()


@requires_playwright
class Serializer(PwCase):
    def test_serialize_keeps_declarative_shadow_roots_and_sanitize_strips_scripts(self):
        from autopilot.tools.capture_fixture import SERIALIZE_JS, sanitize
        page = self.browser.new_page()
        page.set_content('<my-el><template shadowrootmode="open"><input name="n" required>'
                         '<button onclick="x()">go</button></template></my-el><script>1</script>')
        out = sanitize(page.evaluate(SERIALIZE_JS))
        page.close()
        self.assertIn('shadowrootmode="open"', out)
        self.assertIn('name="n"', out)
        self.assertNotIn("<script", out)
        self.assertNotIn("onclick", out)

    def test_fixture_is_clean(self):
        self.assertIn("SYNTHETIC", HTML.split("\n", 2)[1])
        self.assertNotRegex(HTML, r"(?i)<script|\son\w+\s*=|javascript:|@\w+\.\w+")
        self.assertGreater(HTML.count('shadowrootmode="open"'), 0)


if __name__ == "__main__":
    unittest.main()


class ApplyButtonPattern(unittest.TestCase):
    def test_only_the_plain_apply_button_matches(self):
        from autopilot.adapters.smartrecruiters import APPLY_BUTTON
        for name in ("Apply", "Apply now", "I'm interested", "Im interested", "Apply for this job"):
            self.assertTrue(APPLY_BUTTON.search(name), name)
        for name in ("Apply with LinkedIn", "Apply with Indeed", "Apply with Google", "Applying tips"):
            self.assertFalse(APPLY_BUTTON.search(name), name)
