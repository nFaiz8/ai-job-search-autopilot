import html as htmllib
import json
import re
import unittest

from autopilot.adapters.base import Park
from autopilot.adapters.lever import Lever, apply_url, merge_cards
from autopilot.models import Field
from tests.autopilot.helpers import FIXTURES, requires_playwright

HTML = (FIXTURES / "lever_apply.html").read_text()
UUID = "90243e7a-fd6e-4a80-8c82-eb380e7ab38c"


def ws(s: str) -> str:
    return " ".join(s.split())


def templates_from_fixture() -> dict:
    out = {}
    for name, value in re.findall(r'name="cards\[([^\]]+)\]\[baseTemplate\]"\s+value="([^"]*)"', HTML):
        out[name] = json.loads(htmllib.unescape(value))
    for value, name in re.findall(r'value="([^"]*)"\s+name="cards\[([^\]]+)\]\[baseTemplate\]"', HTML):
        out[name] = json.loads(htmllib.unescape(value))
    return out


class StubPage:
    def __init__(self, raw):
        self.raw = raw

    def evaluate(self, js, *a):
        return self.raw


class Pure(unittest.TestCase):
    def test_apply_url(self):
        want = f"https://jobs.lever.co/acme/{UUID}/apply"
        for u in (f"https://jobs.lever.co/acme/{UUID}", f"https://jobs.lever.co/acme/{UUID}/",
                  f"https://jobs.lever.co/acme/{UUID}/apply", f"https://jobs.lever.co/acme/{UUID}?lever-source=x"):
            self.assertEqual(apply_url(u), want, u)

    def test_apply_url_keeps_the_eu_host(self):
        want = f"https://jobs.eu.lever.co/cirrus/{UUID}/apply"
        for u in (f"https://jobs.eu.lever.co/cirrus/{UUID}", f"https://jobs.eu.lever.co/cirrus/{UUID}/apply"):
            self.assertEqual(apply_url(u), want, u)
        self.assertTrue(Lever.CONFIRM_URL.search(f"https://jobs.eu.lever.co/cirrus/{UUID}/thanks"))
        self.assertFalse(Lever.CONFIRM_URL.search(f"https://jobs.eu.lever.co.evil.example/cirrus/{UUID}/thanks"))

    def test_apply_url_rejects_other_shapes(self):
        for u in ("https://jobs.lever.co/acme/123", "https://jobs.lever.co/acme", "https://jobs.lever.co/",
                  f"http://jobs.lever.co/acme/{UUID}", f"https://jobs.us.lever.co/acme/{UUID}",
                  f"https://evil.example/jobs.lever.co/acme/{UUID}", f"https://jobs.lever.co.evil.example/acme/{UUID}",
                  f"https://jobs.lever.co/acme/{UUID}/thanks", f"https://jobs.lever.co/acme/{UUID}/apply/extra",
                  f"https://jobs.lever.co/acme/{UUID}x", "https://example.com/careers"):
            with self.assertRaisesRegex(Park, "unsupported lever url"):
                apply_url(u)

    def test_merge_cards(self):
        tpl = {"c1": {"fields": [{"text": "Are you a U.S. Person?", "type": "multiple-choice", "required": True,
                                  "options": [{"text": "Yes"}, {"text": "No"}]},
                                 {"text": "Anything else?", "type": "textarea", "required": False}]}}
        fields = [Field(key="cards[c1][field0]", label="?", kind="radio", required=False,
                        selector='[name="cards[c1][field0]"]', options=["Yes", "No"]),
                  Field(key="cards[c1][field1]", label="?", kind="textarea", required=True,
                        selector='[name="cards[c1][field1]"]')]
        out = merge_cards(fields, tpl)
        self.assertEqual((out[0].label, out[0].required, out[0].options), ("Are you a U.S. Person?", True, ["Yes", "No"]))
        self.assertEqual((out[1].label, out[1].required), ("Anything else?", False))

    def test_required_card_field_without_control_parks(self):
        tpl = {"c1": {"fields": [{"text": "Why  us?\n", "type": "textarea", "required": True}]}}
        with self.assertRaisesRegex(Park, "required question not on the page: Why us\\?"):
            merge_cards([], tpl)

    def test_optional_card_field_without_control_is_ignored(self):
        tpl = {"c1": {"fields": [{"text": "Extra", "type": "textarea", "required": False}]}}
        self.assertEqual(merge_cards([], tpl), [])

    def test_malformed_template_json_parks(self):
        for bad in ("{not json", "[1, 2]", '{"fields": "x"}'):
            with self.assertRaisesRegex(Park, "unreadable lever question template"):
                Lever().augment(StubPage({"c1": bad}), [])

    def test_malformed_template_shape_parks_in_merge(self):
        with self.assertRaises(Park):
            merge_cards([], {"c1": {"fields": ["oops"]}})

    def test_confirmation_url(self):
        c = Lever.CONFIRM_URL
        self.assertTrue(c.search(f"https://jobs.lever.co/acme/{UUID}/thanks"))
        self.assertTrue(c.search(f"https://jobs.lever.co/acme/{UUID}/thanks/"))
        self.assertTrue(c.search(f"https://jobs.lever.co/acme/{UUID}/thanks?x=1"))

    def test_confirmation_url_is_anchored_to_the_path(self):
        c = Lever.CONFIRM_URL
        for u in (f"https://jobs.lever.co/acme/{UUID}", f"https://jobs.lever.co/acme/{UUID}/apply",
                  f"https://jobs.lever.co/thanks/{UUID}/apply", f"https://jobs.lever.co/thanks/{UUID}",
                  f"https://jobs.lever.co/thanksco/{UUID}/apply", f"https://jobs.lever.co/acme/{UUID}/thanks-for-all",
                  f"https://jobs.lever.co/acme/{UUID}/apply?next=/thanks", f"https://jobs.lever.co/acme/{UUID}/apply#/thanks",
                  f"https://evil.example/?u=https://jobs.lever.co/acme/{UUID}/thanks",
                  f"https://jobs.lever.co.evil.example/acme/{UUID}/thanks"):
            self.assertFalse(c.search(u), u)


def load(p):
    page = p.chromium.launch(headless=True).new_page()
    target = f"https://jobs.lever.co/acme/{UUID}/apply"
    page.route("**/*", lambda r: r.fulfill(body=HTML, content_type="text/html")
               if r.request.url == target else r.abort())      # hermetic: no other host is reachable
    page.goto(target)
    return page


# Stand-in for Lever's (stripped) typeahead script.
TYPEAHEAD = """([suggest, setsHidden, geocode]) => {
  const input = document.querySelector('#location-input'), box = document.querySelector('.dropdown-results');
  input.addEventListener('input', () => { box.innerHTML = ''; });   // any edit drops stale suggestions
  input.addEventListener('keyup', () => {             // the real widget ignores programmatic input events
    box.innerHTML = ''; box.parentElement.style.display = 'flex';
    for (const s of suggest.filter(x => geocode || x.toLowerCase().startsWith(input.value.toLowerCase()))) {
      const d = document.createElement('div'); d.className = 'dropdown-result'; d.textContent = s;
      d.addEventListener('click', () => { input.value = s; if (setsHidden) document.querySelector('#selected-location').value = s; });
      box.appendChild(d);
    }
  });
}"""


@requires_playwright
class Dom(unittest.TestCase):
    def test_dump_fixture_covers_every_card_field(self):
        from playwright.sync_api import sync_playwright
        with sync_playwright() as p:
            page = load(p)
            form = Lever().dump(page, 0)
            page.context.browser.close()
        by = {f.key: f for f in form.fields}
        for key in ("name", "email"):
            self.assertTrue(by[key].required, key)
        self.assertIn("phone", by)               # optional on this posting
        self.assertFalse(by["phone"].required)
        self.assertEqual(by["resume-upload-input"].kind, "file")   # key is the element id
        cards = templates_from_fixture()
        self.assertTrue(cards)
        for cid, tpl in cards.items():
            for i, spec in enumerate(tpl["fields"]):
                key = f"cards[{cid}][field{i}]"
                self.assertIn(key, by, spec["text"])
                self.assertEqual(by[key].label, ws(spec["text"]))
                self.assertEqual(by[key].required, bool(spec.get("required")))

    def test_select2_university_picker_is_dumped_and_filled(self):
        """Lever's university question is a select2 widget over an aria-hidden native <select> (seen live on
        jobs.eu.lever.co/cirrus, 2026-10-15); it was missing from the dump, so the required question parked."""
        from playwright.sync_api import sync_playwright

        from autopilot.models import Answers
        key = "cards[84970db9-1438-428f-8338-3f614e389510][field0]"
        with sync_playwright() as p:
            page = load(p)
            page.evaluate("""(key) => {
              const li = document.createElement('li'); li.className = 'application-question custom-question';
              li.innerHTML = '<div class="application-label"><div class="text">Which university do you attend?' +
                '<span class="required">✱</span></div></div><div class="application-field"><select required ' +
                'id="university-picker-84970db9-1438-428f-8338-3f614e389510-0" ' +
                'tabindex="-1" aria-hidden="true" class="select2-hidden-accessible" style="border:0;clip:rect(0 0 0 0);' +
                'height:1px;margin:-1px;overflow:hidden;padding:0;position:absolute;width:1px">' +
                '<option value="">Select a university or college</option><option value="Bond University">Bond ' +
                'University</option><option value="Other">Other</option></select></div>';
              li.querySelector('select').name = key;
              document.querySelector('#application-form').appendChild(li);
            }""", key)
            form = Lever().dump(page, 0)
            f = {x.key: x for x in form.fields}[key]
            self.assertEqual((f.kind, f.required, f.options), ("select", True, ["Bond University", "Other"]))
            Lever().fill(page, form, Answers(values={key: "Other"}), {})
            self.assertEqual(page.evaluate("(k) => document.querySelector(`[name=\"${k}\"]`).value", key), "Other")
            page.context.browser.close()

    def _fill_location(self, suggestions, value, sets_hidden=True, geocode=False):
        from playwright.sync_api import sync_playwright

        from autopilot.models import Answers
        with sync_playwright() as p:
            page = load(p)
            page.evaluate(TYPEAHEAD, [suggestions, sets_hidden, geocode])
            form = Lever().dump(page, 0)
            try:
                Lever().fill(page, form, Answers(values={"location-input": value}), {})
                return page.evaluate("document.querySelector('#selected-location').value")
            finally:
                page.context.browser.close()

    def test_location_is_picked_from_the_typeahead_and_read_back(self):
        sel = self._fill_location(["Zurich, Switzerland", "Zurich Heights, USA"], "Zurich, Switzerland")
        self.assertEqual(sel, "Zurich, Switzerland")

    def test_location_country_spelling_is_equivalent(self):
        sel = self._fill_location(["Springfield, NJ, USA", "Springfield, Township of Springfield, NJ, USA"],
                                  "Springfield, NJ, United States", geocode=True)   # live Lever, 2026-10-15
        self.assertEqual(sel, "Springfield, NJ, USA")

    def test_location_unique_prefix_is_accepted(self):
        sel = self._fill_location(["Zurich, Switzerland", "Zug, Switzerland"], "Zurich")
        self.assertEqual(sel, "Zurich, Switzerland")

    def test_location_without_matching_suggestion_parks(self):
        with self.assertRaisesRegex(Park, "not offered"):
            self._fill_location(["Zurich, Switzerland", "Zurich, USA"], "Zurich")          # two Zurichs: ambiguous
        with self.assertRaisesRegex(Park, "not offered"):
            self._fill_location(["Zurich Heights, USA"], "Zurich")

    def test_location_typed_but_never_selectable_parks(self):
        with self.assertRaisesRegex(Park, "value did not stick"):
            self._fill_location([], "Zurich, Switzerland")

    def test_location_click_that_leaves_no_selection_parks(self):
        with self.assertRaisesRegex(Park, "value did not stick"):
            self._fill_location(["Zurich, Switzerland"], "Zurich, Switzerland", sets_hidden=False)
