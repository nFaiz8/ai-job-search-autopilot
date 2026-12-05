import json
from pathlib import Path
import unittest

import urllib.error
from unittest import mock

from autopilot.adapters import greenhouse
from autopilot.adapters.base import Park, Transient
from autopilot.adapters.greenhouse import Greenhouse, api_url, embed_url, merge_schema
from autopilot.tools.capture_fixture import sanitize
from autopilot.models import Field
from tests.autopilot.helpers import FIXTURES, requires_playwright

API = json.loads((FIXTURES / "greenhouse_atoms.json").read_text())
URL = "https://job-boards.greenhouse.io/atoms/jobs/8869094002"
HTML = (FIXTURES / "greenhouse_atoms.html").read_text()


def dom_fields(*extra, drop=("resume_text", "cover_letter_text")):
    """One DOM field per API field (kind taken from the API), minus the ones a real page lacks, plus overrides."""
    kind = {"input_text": "text", "textarea": "textarea", "input_file": "file"}
    out = {}
    for q in greenhouse._questions(API):
        for f in q["fields"]:
            if f["name"] not in drop:
                out[f["name"]] = Field(key=f["name"], label="", kind=kind.get(f["type"], "combobox"), required=False,
                                       selector=f'[id="{f["name"]}"]')
    for f in extra:
        out[f.key] = f
    return list(out.values())


class Pure(unittest.TestCase):
    def test_api_url(self):
        self.assertEqual(api_url(URL), "https://boards-api.greenhouse.io/v1/boards/atoms/jobs/8869094002?questions=true")

    def test_merge_sets_options_and_required(self):
        fields = dom_fields(Field(key="country", label="Country", kind="combobox", required=False,
                                  selector='[id="country"]'))
        out = {f.key: f for f in merge_schema(fields, API)}
        self.assertEqual(out["question_38674925002"].options, ["Yes", "No"])
        self.assertTrue(out["question_38674925002"].required)
        self.assertTrue(out["first_name"].required)
        self.assertEqual(out["country"].options, [])          # not in API: left for discovery

    def test_compliance_questions_included(self):
        out = {f.key: f for f in merge_schema(dom_fields(), API)}
        self.assertIn("I don't wish to answer", out["veteran_status"].options)

    def test_confirmation_url(self):
        c = Greenhouse.CONFIRM_URL
        self.assertTrue(c.search("https://job-boards.greenhouse.io/atoms/jobs/1/confirmation"))
        self.assertTrue(c.search("https://job-boards.greenhouse.io/atoms/jobs/1/confirmation?x=1"))
        self.assertFalse(c.search(URL))
        self.assertFalse(c.search("https://job-boards.greenhouse.io/confirmationlabs/jobs/1"))
        self.assertFalse(c.search("https://job-boards.greenhouse.io/confirmationlabs/jobs/1/apply"))

    def test_required_question_missing_from_page_parks(self):
        api = {"questions": [{"label": "Why us?", "required": True,
                              "fields": [{"name": "question_9", "type": "textarea", "values": []}]}]}
        with self.assertRaisesRegex(Park, "required question not on the page: Why us"):
            merge_schema([], api)

    def test_optional_unmatched_fields_ignored(self):
        fields = dom_fields()                              # resume_text, cover_letter_text absent from the DOM
        self.assertEqual(len(merge_schema(fields, API)), len(fields))

    def test_kind_conflict_parks(self):
        f = Field(key="first_name", label="", kind="text", required=False, selector="x")
        api = {"questions": [{"label": "A", "required": False,
                              "fields": [{"name": "first_name", "type": "input_file", "values": []}]}]}
        with self.assertRaises(Park):
            merge_schema([f], api)
        self.assertEqual(f.kind, "text")

    def test_api_url_forms(self):
        want = "https://boards-api.greenhouse.io/v1/boards/atoms/jobs/8869094002?questions=true"
        for u in ("https://boards.greenhouse.io/atoms/jobs/8869094002",
                  "https://job-boards.greenhouse.io/atoms/jobs/8869094002/",
                  "https://job-boards.greenhouse.io/embed/job_app?for=atoms&token=8869094002",
                  "https://job-boards.greenhouse.io/atoms?gh_jid=8869094002",
                  "https://boards.greenhouse.io/embed/job_board?for=atoms&gh_jid=8869094002"):
            self.assertEqual(api_url(u), want, u)

    def test_embed_url(self):
        self.assertEqual(embed_url("https://job-boards.greenhouse.io/flyzipline/jobs/8020865003"),
                         "https://job-boards.greenhouse.io/embed/job_app?for=flyzipline&token=8020865003")
        with self.assertRaises(Park):
            embed_url("https://www.zipline.com/open-roles/8020865003?gh_jid=8020865003")

    # Zipline's live form (2026-10-15): checkbox multi-select, location on #candidate-location, and a hidden-only
    # latitude/longitude question with no control on the page.
    ZIPLINE_API = {"questions": [
        {"label": "Work authorization", "required": True,
         "fields": [{"name": "question_1[]", "type": "multi_value_multi_select", "values": [{"label": "US citizen"}]}]},
        {"label": "Spring?", "required": True,
         "fields": [{"name": "question_2", "type": "multi_value_single_select", "values": [{"label": "No"}]}]}],
        "location_questions": [
            {"label": "Longitude", "required": True, "fields": [{"name": "longitude", "type": "input_hidden"}]},
            {"label": "Latitude", "required": True, "fields": [{"name": "latitude", "type": "input_hidden"}]},
            {"label": "Location", "required": True, "fields": [{"name": "location", "type": "input_text"}]}]}

    def test_merge_zipline_shapes(self):
        dom = [Field(key="question_1[]", label="", kind="checkbox", required=False, selector="x"),
               Field(key="question_2", label="", kind="radio", required=False, selector="y"),
               Field(key="candidate-location", label="", kind="combobox", required=False, selector="z")]
        by = {f.key: f for f in merge_schema(dom, self.ZIPLINE_API)}
        self.assertEqual((by["candidate-location"].label, by["candidate-location"].required), ("Location", True))
        self.assertEqual(by["question_1[]"].options, ["US citizen"])
        self.assertEqual(by["question_2"].label, "Spring?")
        with self.assertRaisesRegex(Park, "required question not on the page: Location"):
            merge_schema(dom[:2], self.ZIPLINE_API)          # no location control at all still parks

    def test_multi_select_combobox_is_marked_multiple(self):
        # Samsara's live form (2026-10-15): "Select all that apply" rendered as a react-select combobox.
        dom = [Field(key="question_1[]", label="", kind="combobox", required=False, selector="x"),
               Field(key="question_2", label="", kind="combobox", required=False, selector="y")]
        api = {"questions": [dict(q) for q in self.ZIPLINE_API["questions"]]}
        by = {f.key: f for f in merge_schema(dom, api)}
        self.assertTrue(by["question_1[]"].multiple)
        self.assertFalse(by["question_2"].multiple)

    def test_api_url_unsupported(self):
        for u in ("https://example.com/atoms/jobs/8869094002", "https://job-boards.greenhouse.io/atoms",
                  "https://job-boards.greenhouse.io/at%2Foms/jobs/12", "https://job-boards.greenhouse.io/atoms/jobs/abc",
                  "https://evilgreenhouse.io/atoms?gh_jid=1"):
            with self.assertRaisesRegex(Park, "unsupported greenhouse url"):
                api_url(u)

    def test_fetch_json_wraps_errors(self):
        def raising(e):
            return mock.patch("urllib.request.urlopen", side_effect=e)
        for e in (urllib.error.HTTPError("u", 404, "nf", {}, None), urllib.error.URLError("down"), TimeoutError()):
            with raising(e), self.assertRaisesRegex(Transient, "greenhouse schema unavailable"):
                greenhouse.fetch_json("https://x")
        for body in (b"not json", b"[1]"):
            resp = mock.MagicMock()
            resp.__enter__.return_value.read.return_value = body
            with mock.patch("urllib.request.urlopen", return_value=resp), \
                    self.assertRaisesRegex(Park, "greenhouse schema unavailable"):
                greenhouse.fetch_json("https://x")

    def test_sanitize(self):
        html = ('<div onclick="x()" onmouseover=\'y()\' onfocus=z() id="k"><script>a()</script>'
                '<noscript><img src="t.gif"></noscript><a href="javascript:evil()">l</a>'
                "<a href='javascript:evil()'>m</a><a href=javascript:evil()>n</a>"
                '<img src="javascript:q()"><a href="/ok" src="https://ok/x.png">o</a></div>')
        out = sanitize(html)
        for bad in ("onclick", "onmouseover", "onfocus", "<script", "noscript", "javascript:", "t.gif"):
            self.assertNotIn(bad, out)
        self.assertIn('id="k"', out)
        self.assertIn('href="/ok"', out)
        self.assertIn('src="https://ok/x.png"', out)

    def test_fixture_is_sanitized(self):
        self.assertEqual(sanitize(HTML), HTML)


@requires_playwright
class Dom(unittest.TestCase):
    def _page(self, p):
        b = p.chromium.launch(headless=True)
        page = b.new_page()
        page.route("**/*", lambda r: r.fulfill(body=HTML, content_type="text/html")
                   if r.request.url == URL else r.abort())      # hermetic: no other host is reachable
        page.goto(URL)
        return b, page

    def test_company_site_redirect_falls_back_to_the_embed_form(self):
        from playwright.sync_api import sync_playwright
        site = "https://www.atoms.example/careers?gh_jid=8869094002"
        embed = "https://job-boards.greenhouse.io/embed/job_app?for=atoms&token=8869094002"

        def route(r):
            if r.request.url == URL:
                r.fulfill(body=f"<script>location.replace({site!r})</script>", content_type="text/html")
            elif r.request.url == site:
                r.fulfill(body="<html><body><iframe></iframe></body></html>", content_type="text/html")
            elif r.request.url == embed:
                r.fulfill(body=HTML, content_type="text/html")
            else:
                r.abort()
        with sync_playwright() as p:
            b = p.chromium.launch(headless=True)
            page = b.new_page()
            page.route("**/*", route)
            Greenhouse().open(page, URL)
            self.assertEqual(page.url, embed)
            self.assertEqual(page.locator(Greenhouse.ROOT).count(), 1)
            b.close()

    def test_options_come_from_the_comboboxes_own_listbox(self):
        """Live Zipline (2026-10-15): a hidden phone-country listbox (244 options) stays in the DOM and was read
        as the options of every other combobox (Location, End date month)."""
        from playwright.sync_api import sync_playwright
        html = """<ul id="iti-0__country-listbox" role="listbox" style="display:none">
          <li role="option">Afghanistan+93</li><li role="option">United States+1</li></ul>
          <input id="month" role="combobox" aria-controls="month-listbox" aria-expanded="false">
          <div id="menu"></div>
          <script>
          const m = document.getElementById('month');
          m.addEventListener('click', () => { document.getElementById('menu').innerHTML =
            '<div id="month-listbox" role="listbox"><div role="option">December</div><div role="option">November</div></div>'; });
          document.addEventListener('keydown', e => { if (e.key === 'Escape') document.getElementById('menu').innerHTML = ''; });
          </script>
          <input id="free" role="combobox">"""
        with sync_playwright() as p:
            b = p.chromium.launch(headless=True)
            page = b.new_page()
            page.set_content(html)
            a = Greenhouse()
            month = Field(key="month", label="End date month", kind="combobox", required=True, selector="#month")
            free = Field(key="free", label="Location", kind="combobox", required=True, selector="#free")
            self.assertEqual(a.discover_options(page, month), ["December", "November"])
            self.assertEqual(a.discover_options(page, free), [])         # hidden foreign options never count
            b.close()

    def _upload_with_chip(self, chip_name):
        import tempfile
        from playwright.sync_api import sync_playwright

        from autopilot.models import Answers, FormPage
        path = Path(tempfile.mkdtemp()) / "Alex Rivera Resume.pdf"
        path.write_bytes(b"%PDF-1.4")
        html = f"""<form id="application-form"><div id="w"><input id="resume" type="file"></div></form><script>
          document.getElementById('resume').addEventListener('change', e => {{ e.target.value = '';   // cleared at once
            setTimeout(() => {{ document.getElementById('w').innerHTML =
              '<span class="body body__secondary">{chip_name}</span>'; }}, 4500); }});      // chip after the upload
          </script>"""
        with sync_playwright() as p:
            b = p.chromium.launch(headless=True)
            page = b.new_page()
            page.set_content(html)
            f = Field(key="resume", label="Resume/CV", kind="file", required=True, selector='[id="resume"]')
            form = FormPage(url=URL, ats="greenhouse", index=0, fields=[f], final=True)
            try:
                Greenhouse().fill(page, form, Answers(values={"resume": "@cv"}), {"@cv": str(path)})
            finally:
                b.close()

    def test_upload_swapped_for_a_filename_chip_is_registered(self):
        """Live Greenhouse (2026-10-15): the file input is removed once a file is attached."""
        self._upload_with_chip("Alex Rivera Resume.pdf")
        with self.assertRaisesRegex(Park, "value did not stick for Resume/CV"):
            self._upload_with_chip("someone_else.pdf")

    def test_dump_fixture(self):
        from playwright.sync_api import sync_playwright
        with sync_playwright() as p:
            b, page = self._page(p)
            a = Greenhouse()
            a.schema_fetcher = lambda u: API
            a.discover_options = lambda page, f: []            # static fixture: comboboxes have no JS
            form = a.dump(page, 0)
            b.close()
        by = {f.key: f for f in form.fields}
        for key in ("first_name", "last_name", "email", "question_38674925002", "question_38674926002"):
            self.assertIn(key, by)
            self.assertTrue(by[key].required, key)
        self.assertEqual(by["resume"].kind, "file")
        self.assertEqual(by["question_38674926002"].options, ["Yes", "No"])

    def test_combobox_value_reads_react_select_single_value(self):
        from playwright.sync_api import sync_playwright
        f = Field(key="question_38674925002", label="x", kind="combobox", required=True,
                  selector='[id="question_38674925002"]', options=["Yes", "No"])
        a = Greenhouse()
        with sync_playwright() as p:
            b, page = self._page(p)
            before = a.combobox_value(page, f)
            default_before = super(Greenhouse, a).combobox_value(page, f)
            # what react-select renders after choosing an option: the placeholder is replaced by a single-value sibling
            page.evaluate("""() => { const ph = document.querySelector('#react-select-question_38674925002-placeholder');
              ph.outerHTML = '<div class="select__single-value remix-css-x-singleValue">Yes</div>'; }""")
            after = a.combobox_value(page, f)
            default_after = super(Greenhouse, a).combobox_value(page, f)
            b.close()
        self.assertEqual(before, "")                  # the "Select..." placeholder is not a value
        self.assertEqual(after, "Yes")
        self.assertEqual(default_before.strip(), "")
        self.assertEqual(default_after.strip(), "")   # base default cannot see it: the override is needed

    def test_place_search_that_matches_city_names_only(self):
        """Live Greenhouse location box (2026-10-15): fill() shows nothing and only a typed city name has results."""
        from playwright.sync_api import sync_playwright

        from autopilot.models import Answers, FormPage
        html = """<form id="application-form"><div class="select__control"><div id="val"></div>
          <input id="candidate-location" role="combobox" aria-controls="loc-listbox"></div><div id="menu"></div></form>
          <script>
          const box = document.getElementById('candidate-location'), menu = document.getElementById('menu');
          box.addEventListener('input', () => { menu.innerHTML = ''; });
          box.addEventListener('keyup', () => {
            if (box.value.toLowerCase() !== 'springfield') return;
            menu.innerHTML = '<div id="loc-listbox" role="listbox"><div role="option">Springfield Township, New Jersey, ' +
              'United States</div><div role="option">Township of Springfield, New Jersey, United States</div></div>';
            for (const o of menu.querySelectorAll('[role=option]')) o.addEventListener('click', () => {
              document.getElementById('val').innerHTML = '<div class="select__single-value">' + o.textContent + '</div>';
              menu.innerHTML = ''; });
          });
          </script>"""
        with sync_playwright() as p:
            b = p.chromium.launch(headless=True)
            page = b.new_page()
            page.set_content(html)
            f = Field(key="candidate-location", label="Location", kind="combobox", required=True,
                      selector="#candidate-location")
            Greenhouse().fill(page, FormPage(url=URL, ats="greenhouse", index=0, fields=[f], final=True),
                              Answers(values={"candidate-location": "Springfield, NJ, United States"}), {})
            shown = Greenhouse().combobox_value(page, f)
            b.close()
        self.assertEqual(shown, "Springfield Township, New Jersey, United States")

    def test_phone_country_flag_reads_back_as_the_country(self):
        """Live Greenhouse (2026-10-15): the chosen phone country shows only a flag and "+1"."""
        from playwright.sync_api import sync_playwright
        f = Field(key="country", label="Country", kind="combobox", required=True, selector="#country")
        html = """<div class="select__control"><div class="select__single-value"><div class="iti__flag {iso}"></div>
          <span>+1</span></div><input id="country" role="combobox"></div>"""
        with sync_playwright() as p:
            b = p.chromium.launch(headless=True)
            page = b.new_page()
            page.set_content(html.format(iso="iti__us"))
            us = Greenhouse().combobox_value(page, f)
            page.set_content(html.format(iso="iti__ca"))
            ca = Greenhouse().combobox_value(page, f)
            b.close()
        self.assertEqual(us, "United States +1")
        self.assertEqual(ca, "+1")                     # unmapped: never confirms "United States +1"

    def test_fill_combobox_checks_react_select_value(self):
        from playwright.sync_api import sync_playwright

        from autopilot.adapters.base import Park
        from autopilot.models import FormPage
        f = Field(key="question_38674925002", label="x", kind="combobox", required=True,
                  selector='[id="question_38674925002"]', options=["Yes", "No"])
        form = FormPage(url=URL, ats="greenhouse", index=0, fields=[f])

        class Answers:
            values = {"question_38674925002": "Yes"}
        a = Greenhouse()

        def choose(page, field, values):      # stand-in for the click; the static fixture has no JS
            page.evaluate("""() => { document.querySelector('#react-select-question_38674925002-placeholder')
              .outerHTML = '<div class="select__single-value">Yes</div>'; }""")
        with sync_playwright() as p:
            b, page = self._page(p)
            a.choose_combobox = lambda pg, fl, vals: None
            with self.assertRaises(Park):          # nothing chosen: must not read back as success
                a.fill(page, form, Answers(), {})
            a.choose_combobox = choose
            a.fill(page, form, Answers(), {})      # chosen: read-back passes
            b.close()

    def test_combobox_value_ignores_other_selects(self):
        from playwright.sync_api import sync_playwright

        from autopilot.models import FormPage
        f = Field(key="question_38674925002", label="x", kind="combobox", required=True,
                  selector='[id="question_38674925002"]', options=["Yes", "No"])
        form = FormPage(url=URL, ats="greenhouse", index=0, fields=[f])

        class Answers:
            values = {"question_38674925002": "Yes"}
        a = Greenhouse()
        a.choose_combobox = lambda pg, fl, vals: None
        with sync_playwright() as p:
            b, page = self._page(p)
            page.evaluate("""() => { document.querySelector('#react-select-question_38674926002-placeholder')
              .outerHTML = '<div class="select__single-value">Yes</div>'; }""")   # the OTHER select has a value
            self.assertEqual(a.combobox_value(page, f), "")
            with self.assertRaises(Park):
                a.fill(page, form, Answers(), {})
            page.evaluate("""() => { const c = document.querySelector('#question_38674925002').closest('.select__control');
              c.className = 'plain'; }""")                                        # no select__control ancestor at all
            self.assertEqual(a.combobox_value(page, f), "")
            b.close()
