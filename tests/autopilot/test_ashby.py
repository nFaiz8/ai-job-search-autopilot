import http.client
import json
import unittest
import urllib.error
from unittest import mock

from autopilot.adapters import ashby
from autopilot.adapters.ashby import Ashby, fetch_form, parse_url, schema_fields
from autopilot.adapters.base import Park, Transient
from autopilot.models import Answers
from tests.autopilot.helpers import FIXTURES, requires_playwright

FORM = json.loads((FIXTURES / "ashby_etched.json").read_text())
UUID = "904ddf46-55fc-4a8f-8b49-f32cfe88116a"
URL = f"https://jobs.ashbyhq.com/etched/{UUID}"


def form_of(*entries) -> dict:
    """entries: (path, title, type, required[, options])"""
    return {"sections": [{"title": "s", "fieldEntries": [
        {"isRequired": e[3], "field": {"path": e[0], "title": e[1], "type": e[2],
                                       "selectableValues": [{"label": o} for o in (e[4] if len(e) > 4 else [])]}}
        for e in entries]}]}


class FakeResponse:
    def __init__(self, payload):
        self.payload = payload

    def read(self, *a):
        return self.payload if isinstance(self.payload, bytes) else json.dumps(self.payload).encode()

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class StubPage:
    url = URL + "/application"

    def __init__(self, found):
        self.found = found

    def evaluate(self, js, *a):
        return self.found


def dump_stub(form, found):
    a = Ashby()
    a.form_fetcher = lambda url: form
    return a.dump(StubPage(found), 0)


class Pure(unittest.TestCase):
    def test_parse_url(self):
        want = ("etched", UUID)
        for u in (URL, URL + "/", URL + "/application", URL + "/application/", URL + "/application?utm_source=x"):
            self.assertEqual(parse_url(u), want, u)

    def test_parse_url_rejects_other_shapes(self):
        for u in ("https://jobs.ashbyhq.com/etched", "https://jobs.ashbyhq.com/", f"http://jobs.ashbyhq.com/etched/{UUID}",
                  f"https://evil.example/jobs.ashbyhq.com/etched/{UUID}", f"https://jobs.ashbyhq.com.evil.example/etched/{UUID}",
                  f"https://api.ashbyhq.com/etched/{UUID}", f"https://jobs.ashbyhq.com:8443/etched/{UUID}",
                  f"https://user@jobs.ashbyhq.com/etched/{UUID}", f"https://jobs.ashbyhq.com/et%20ched/{UUID}",
                  f"https://jobs.ashbyhq.com/et/ched/{UUID}", "https://jobs.ashbyhq.com/etched/123",
                  f"https://jobs.ashbyhq.com/etched/{UUID}x", f"https://jobs.ashbyhq.com/etched/{UUID}/apply",
                  f"https://jobs.ashbyhq.com/etched/{UUID}/application/extra", "https://example.com/careers", ""):
            with self.assertRaisesRegex(Park, "unsupported ashby url"):
                parse_url(u)

    def test_schema_fields(self):
        spec = {s["path"]: s for s in schema_fields(FORM)}
        self.assertTrue(spec["_systemfield_name"]["required"])
        self.assertEqual(spec["_systemfield_resume"]["type"], "File")
        selects = [s for s in spec.values() if s["type"] in ("ValueSelect", "MultiValueSelect")]
        self.assertTrue(selects and all(s["options"] for s in selects))

    def test_fetch_form_ok(self):
        payload = {"data": {"jobPosting": {"applicationForm": FORM}}}
        with mock.patch("urllib.request.urlopen", return_value=FakeResponse(payload)) as op:
            self.assertEqual(fetch_form(URL + "/application"), FORM)
        req = op.call_args[0][0]
        self.assertEqual(req.full_url, ashby.GQL)
        self.assertNotIn("descriptionPlainText", ashby.QUERY)

    def test_fetch_form_failures_park(self):
        cases = {"http error": urllib.error.HTTPError(ashby.GQL, 500, "boom", {}, None),
                 "url error": urllib.error.URLError("down"), "timeout": TimeoutError("slow"),
                 "bad json": FakeResponse(b"<html>nope"),
                 "graphql errors": FakeResponse({"errors": [{"message": "bad query"}], "data": None}),
                 "null posting": FakeResponse({"data": {"jobPosting": None}}),
                 "missing form": FakeResponse({"data": {"jobPosting": {"id": "x"}}}),
                 "list form": FakeResponse({"data": {"jobPosting": {"applicationForm": []}}}),
                 "non-dict body": FakeResponse([1, 2])}
        for name, outcome in cases.items():
            kw = {"side_effect": outcome} if isinstance(outcome, Exception) else {"return_value": outcome}
            with mock.patch("urllib.request.urlopen", **kw), self.assertRaisesRegex(Transient, "ashby schema unavailable", msg=name):
                fetch_form(URL)

    def test_fetch_form_rejects_bad_url_before_network(self):
        with mock.patch("urllib.request.urlopen") as op, self.assertRaises(Park):
            fetch_form("https://evil.example/etched/" + UUID)
        op.assert_not_called()

    def test_required_field_without_control_parks(self):
        form = form_of(("p1", "Why us?", "LongText", True))
        with self.assertRaisesRegex(Park, "required question not on the page: Why us\\?"):
            dump_stub(form, {"p1": None})

    def test_optional_field_without_control_is_skipped(self):
        form = form_of(("p1", "Why us?", "LongText", False), ("p2", "Name", "String", True))
        out = dump_stub(form, {"p1": None, "p2": {"kind": "text", "selector": "#x"}})
        self.assertEqual([f.key for f in out.fields], ["p2"])

    def test_unknown_type_required_parks_optional_skipped(self):
        found = {"p1": {"kind": "text", "selector": "#a"}, "p2": {"kind": "text", "selector": "#b"}}
        with self.assertRaisesRegex(Park, "unsupported required ashby field type Hologram: Hint"):
            dump_stub(form_of(("p1", "Hint", "Hologram", True)), found)
        out = dump_stub(form_of(("p1", "Hint", "Hologram", False), ("p2", "Name", "String", True)), found)
        self.assertEqual([f.key for f in out.fields], ["p2"])

    def test_http_exception_parks(self):
        with mock.patch("urllib.request.urlopen", side_effect=http.client.IncompleteRead(b"")), \
                self.assertRaisesRegex(Park, "ashby schema unavailable"):
            fetch_form(URL)

    def test_malformed_schema_parks(self):
        for bad in ({"sections": ["oops"]}, {"sections": [{"fieldEntries": ["oops"]}]}, {"sections": [None]},
                    {"sections": [{"fieldEntries": [{"field": {"path": "p", "selectableValues": 5}}]}]},
                    {"sections": [{"fieldEntries": [{"field": {"path": "p", "selectableValues": [{"x": 1}]}}]}]},
                    {"sections": [{"fieldEntries": [{"field": "str"}]}]}):
            with self.assertRaisesRegex(Park, "ashby schema malformed", msg=str(bad)):
                schema_fields(bad)

    def test_open_waits_for_form_and_parks_on_timeout(self):
        page = mock.Mock()
        page.wait_for_selector.side_effect = TimeoutError("t")
        with self.assertRaisesRegex(Transient, "ashby form did not render"):
            Ashby().open(page, URL)
        page.wait_for_selector.assert_called_once_with("[data-field-path]", timeout=15000)

    def test_open_rejects_foreign_url(self):
        with self.assertRaises(Park):
            Ashby().open(mock.Mock(), "https://evil.example/etched/" + UUID)


@requires_playwright
class Dom(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from playwright.sync_api import sync_playwright
        cls.pw = sync_playwright().start()
        cls.browser = cls.pw.chromium.launch(headless=True)

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.pw.stop()

    def page_with(self, html):
        page = self.browser.new_page()
        page.set_content(html)
        return page

    # ---- the captured Etched form --------------------------------------
    def test_every_required_field_resolves_in_fixture(self):
        html = (FIXTURES / "ashby_etched.html").read_text()
        page = self.browser.new_page()
        page.route("**/*", lambda r: r.fulfill(body=html, content_type="text/html")
                   if r.request.url == URL + "/application" else r.abort())   # hermetic
        page.goto(URL + "/application")
        a = Ashby()
        a.form_fetcher = lambda url: FORM
        form = a.dump(page, 0)
        counts = {f.key: page.locator(f.selector).count() for f in form.fields}
        page.close()
        got = {f.key: f for f in form.fields}
        for s in schema_fields(FORM):
            if s["required"]:
                self.assertIn(s["path"], got)
        for key, f in got.items():
            if f.kind in ("radio", "checkbox"):
                self.assertGreaterEqual(counts[key], 2, f.label)
            else:
                self.assertEqual(counts[key], 1, f"selector for {f.label} must match exactly one element")
        self.assertEqual(got["_systemfield_resume"].kind, "file")
        kinds = {s["title"]: got[s["path"]].kind for s in schema_fields(FORM) if s["path"] in got}
        self.assertEqual(kinds["Are you able to work in-person in San Jose this summer?"], "yesno")
        self.assertEqual(kinds["Current Program Type"], "radio")
        self.assertEqual(kinds["Which term(s) would you like to be considered for?"], "checkbox")
        self.assertEqual(got[next(p for p, f in got.items() if f.label == "Current Program Type")].options,
                         next(s["options"] for s in schema_fields(FORM) if s["title"] == "Current Program Type"))

    def test_fixture_required_missing_control_parks(self):
        html = (FIXTURES / "ashby_etched.html").read_text()
        page = self.browser.new_page()
        page.route("**/*", lambda r: r.fulfill(body=html, content_type="text/html")
                   if r.request.url == URL + "/application" else r.abort())   # hermetic
        page.goto(URL + "/application")
        extra = json.loads(json.dumps(FORM))
        extra["sections"][0]["fieldEntries"].append({"isRequired": True, "field": {
            "path": "zz-not-on-page", "title": "Ghost question", "type": "String", "selectableValues": []}})
        a = Ashby()
        a.form_fetcher = lambda url: extra
        with self.assertRaisesRegex(Park, "required question not on the page: Ghost question"):
            a.dump(page, 0)
        extra["sections"][0]["fieldEntries"][-1]["isRequired"] = False
        self.assertNotIn("zz-not-on-page", [f.key for f in a.dump(page, 0).fields])
        page.close()

    # ---- custom combobox (Location / ValueSelect), simulated -----------
    COMBO = """<div data-field-path="loc"><label for="loc">Location</label>
      <div id="w"><input id="loc" role="combobox" aria-expanded="false" autocomplete="off">
      <span id="chosen"></span><ul id="lb" role="listbox" hidden>
      <li role="option">San Jose, CA</li><li role="option">San Francisco, CA</li></ul></div></div>
      <script>
      const inp = document.getElementById('loc'), lb = document.getElementById('lb'), chosen = document.getElementById('chosen');
      inp.addEventListener('click', () => { lb.hidden = false; inp.setAttribute('aria-expanded', 'true'); });
      for (const o of lb.children) o.addEventListener('click', () => {
        lb.hidden = true; inp.setAttribute('aria-expanded', 'false'); inp.value = '';
        if (window.COMMIT !== false) chosen.textContent = o.textContent; });
      </script>"""
    LOC_FORM = form_of(("loc", "Location", "Location", True))

    def test_combobox_commit_is_verified(self):
        page = self.page_with(self.COMBO)
        page.evaluate("window.COMMIT = true")
        a = Ashby()
        a.form_fetcher = lambda url: self.LOC_FORM
        form = a.dump(page, 0)
        self.assertEqual(form.fields[0].kind, "combobox")
        a.fill(page, form, Answers(values={"loc": "San Jose, CA"}), {})
        self.assertIn("San Jose, CA", a.combobox_value(page, form.fields[0]))
        page.close()

    def test_free_location_typeahead_accepts_its_own_spelling(self):
        """Live Ashby (Base Power, 2026-10-15) offers "Springfield, New Jersey, United States" for "Springfield, NJ"."""
        html = self.COMBO.replace("San Jose, CA", "Springfield, New Jersey, United States").replace(
            "San Francisco, CA", "Njoro, Nakuru, Kenya")
        page = self.page_with(html)
        a = Ashby()
        a.form_fetcher = lambda url: self.LOC_FORM
        form = a.dump(page, 0)
        a.fill(page, form, Answers(values={"loc": "Springfield, NJ"}), {})
        self.assertIn("Springfield, New Jersey, United States", a.combobox_value(page, form.fields[0]))
        page.close()

    def test_combobox_value_not_committed_parks(self):
        page = self.page_with(self.COMBO)
        page.evaluate("window.COMMIT = false")
        a = Ashby()
        a.form_fetcher = lambda url: self.LOC_FORM
        form = a.dump(page, 0)
        with self.assertRaisesRegex(Park, "value did not stick"):
            a.fill(page, form, Answers(values={"loc": "San Jose, CA"}), {})
        page.close()

    def test_combobox_option_not_offered_parks(self):
        page = self.page_with(self.COMBO)
        a = Ashby()
        a.form_fetcher = lambda url: self.LOC_FORM
        form = a.dump(page, 0)
        with self.assertRaises(Park):
            a.fill(page, form, Answers(values={"loc": "Zurich, CH"}), {})
        page.close()

    def test_combobox_open_list_does_not_count_as_value(self):
        # An open list contains every option's text; that must not verify a selection.
        page = self.page_with(self.COMBO)
        a = Ashby()
        a.form_fetcher = lambda url: self.LOC_FORM
        form = a.dump(page, 0)
        page.locator(form.fields[0].selector).click()
        self.assertEqual(a.combobox_value(page, form.fields[0]), "")
        page.close()

    # ---- Yes/No ---------------------------------------------------------
    YESNO = """<div data-field-path="b1"><label for="b1">In person?</label><div>
      <button data-option="yes" aria-pressed="false">Yes</button><button data-option="no" aria-pressed="false">No</button>
      <input type="checkbox" name="b1" tabindex="-1"></div></div>
      <script>
      const bs = [...document.querySelectorAll('button')];
      for (const b of bs) b.addEventListener('click', () => { if (window.BROKEN) return;
        bs.forEach(x => x.setAttribute('aria-pressed', String(x === b))); });
      </script>"""
    BOOL_FORM = form_of(("b1", "In person?", "Boolean", True))

    def pressed(self, page):
        return page.evaluate("[...document.querySelectorAll('button')].map(b => b.getAttribute('aria-pressed'))")

    def test_boolean_yes_and_no_verified(self):
        page = self.page_with(self.YESNO)
        a = Ashby()
        a.form_fetcher = lambda url: self.BOOL_FORM
        form = a.dump(page, 0)
        self.assertEqual(form.fields[0].kind, "yesno")
        a.fill(page, form, Answers(values={"b1": True}), {})
        self.assertEqual(self.pressed(page), ["true", "false"])
        a.fill(page, form, Answers(values={"b1": "No"}), {})
        self.assertEqual(self.pressed(page), ["false", "true"])
        page.close()

    def test_boolean_that_does_not_register_parks(self):
        page = self.page_with(self.YESNO)
        page.evaluate("window.BROKEN = true")
        a = Ashby()
        a.form_fetcher = lambda url: self.BOOL_FORM
        form = a.dump(page, 0)
        with self.assertRaisesRegex(Park, "value did not stick"):
            a.fill(page, form, Answers(values={"b1": True}), {})
        page.close()

    def test_boolean_non_yes_no_answer_parks(self):
        page = self.page_with(self.YESNO)
        a = Ashby()
        a.form_fetcher = lambda url: self.BOOL_FORM
        form = a.dump(page, 0)
        for bad in ("maybe", "", None, 1):
            with self.assertRaisesRegex(Park, "not yes/no"):
                a.fill(page, form, Answers(values={"b1": bad}), {})
        self.assertEqual(self.pressed(page), ["false", "false"])
        page.close()

    # ---- confirmation ---------------------------------------------------
    def confirm(self, html):
        page = self.page_with(html)
        try:
            return Ashby().confirmed(page)
        finally:
            page.close()

    def test_thanks_text_with_form_still_visible_is_not_confirmed(self):
        self.assertFalse(self.confirm("<p>Thank you for applying!</p><form><button>Submit Application</button></form>"))

    def test_in_place_confirmation_replaces_form(self):
        self.assertTrue(self.confirm("<h2>Your application was successfully submitted.</h2><p>We will be in touch.</p>"))

    def test_no_text_is_not_confirmed(self):
        self.assertFalse(self.confirm("<p>Loading</p>"))


@requires_playwright
class Ambiguity(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from playwright.sync_api import sync_playwright
        cls.pw = sync_playwright().start()
        cls.browser = cls.pw.chromium.launch(headless=True)

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.pw.stop()

    def run_dump(self, html, form):
        page = self.browser.new_page()
        try:
            page.set_content(html)
            a = Ashby()
            a.form_fetcher = lambda url: form
            return a.dump(page, 0)
        finally:
            page.close()

    def test_phone_box_with_sms_consent_radios_is_a_text_field(self):
        """Seen live on Base Power (2026-10-15): the Phone box also holds a texting-consent radio group."""
        html = ('<div data-field-path="ph"><label for="ph">Phone Number</label>'
                '<input id="ph" name="ph" type="tel" required><div class="consent"><p>Text updates?</p>'
                '<label><input type="radio" name="communicationConsent" value="given">Yes</label>'
                '<label><input type="radio" name="communicationConsent" value="notGiven">No</label></div></div>')
        f = self.run_dump(html, form_of(("ph", "Phone Number", "Phone", True))).fields[0]
        self.assertEqual((f.kind, f.selector), ("text", '[data-autopilot-input="ph"]'))

    def test_duplicate_label_titles_park(self):
        html = ('<div><label for="a">Name</label><input id="a"></div><div><label for="b">Name</label><input id="b"></div>')
        with self.assertRaisesRegex(Park, "required question not on the page: Name"):
            self.run_dump(html, form_of(("p1", "Name", "String", True)))
        self.assertEqual(self.run_dump(html, form_of(("p1", "Name", "String", False))).fields, [])

    def test_label_box_holding_two_questions_parks(self):
        html = ('<div><div><label>Name</label></div><label for="a">Other</label><input id="a"><input id="b"></div>')
        with self.assertRaisesRegex(Park, "required question not on the page: Name"):
            self.run_dump(html, form_of(("p1", "Name", "String", True)))

    def test_box_containing_foreign_field_path_parks(self):
        html = '<div><label>Name</label><div data-field-path="other"><input id="o"></div></div>'
        with self.assertRaisesRegex(Park, "required question not on the page"):
            self.run_dump(html, form_of(("p1", "Name", "String", True)))

    def test_two_paths_resolving_to_one_box_park(self):
        html = '<div><label for="a">First</label><input id="a"><label for="b">Second</label></div>'
        form = form_of(("p1", "First", "String", True), ("p2", "Second", "String", True))
        with self.assertRaisesRegex(Park, "required question not on the page"):
            self.run_dump(html, form)

    def test_text_box_with_no_primary_input_parks(self):
        html = '<div data-field-path="p1"><input id="x"><input id="y"></div>'
        with self.assertRaisesRegex(Park, "required question not on the page"):
            self.run_dump(html, form_of(("p1", "Name", "String", True)))

    def test_phone_prefers_tel_input(self):
        html = '<div data-field-path="p1"><input id="search" type="text"><input id="n" type="tel"></div>'
        f = self.run_dump(html, form_of(("p1", "Phone", "Phone", True))).fields[0]
        self.assertEqual(f.kind, "text")

    # ---- cross-question isolation --------------------------------------
    TWO_YESNO = """
      <div data-field-path="auth"><label>Are you authorized to work in the US?</label><div class="yesno">
        <button data-option="yes" aria-pressed="false">Yes</button><button data-option="no" aria-pressed="false">No</button>
        <input type="checkbox" name="auth" tabindex="-1"></div></div>
      <div data-field-path="spons"><label>Will you now or in the future require sponsorship?</label><div class="yesno">
        <button data-option="yes" aria-pressed="false">Yes</button><button data-option="no" aria-pressed="false">No</button>
        <input type="checkbox" name="spons" tabindex="-1"></div></div>
      <script>
      for (const box of document.querySelectorAll('[data-field-path]')) {
        const bs = [...box.querySelectorAll('button')];
        for (const b of bs) b.addEventListener('click', () => bs.forEach(x => x.setAttribute('aria-pressed', String(x === b))));
      }
      </script>"""

    def test_two_yes_no_questions_stay_isolated(self):
        form = form_of(("auth", "Are you authorized to work in the US?", "Boolean", True),
                       ("spons", "Will you now or in the future require sponsorship?", "Boolean", True))
        page = self.browser.new_page()
        page.set_content(self.TWO_YESNO)
        a = Ashby()
        a.form_fetcher = lambda url: form
        fp = a.dump(page, 0)
        state = lambda k: page.evaluate(
            "k => [...document.querySelector(`[data-field-path=${k}]`).querySelectorAll('button')]"
            ".map(b => b.getAttribute('aria-pressed'))", k)
        a.fill(page, fp, Answers(values={"auth": True, "spons": False}), {})
        self.assertEqual((state("auth"), state("spons")), (["true", "false"], ["false", "true"]))
        a.fill(page, fp, Answers(values={"auth": False, "spons": True}), {})
        self.assertEqual((state("auth"), state("spons")), (["false", "true"], ["true", "false"]))
        page.close()
