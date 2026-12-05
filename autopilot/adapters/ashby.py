"""Ashby hosted forms. Schema from Ashby's GraphQL; each field's control is located in the live DOM and tagged
with data-autopilot-key so fill() hits exactly the element the dump described."""
import http.client
import json
import re
import urllib.error
import urllib.request
from urllib.parse import urlsplit

from autopilot.adapters import register
from autopilot.adapters.base import Adapter, Park, Transient, _norm
from autopilot.models import Field, FormPage

HOST = "jobs.ashbyhq.com"
GQL = f"https://{HOST}/api/non-user-graphql?op=ApiJobPosting"
QUERY = ("query ApiJobPosting($organizationHostedJobsPageName: String!, $jobPostingId: String!) { "
         "jobPosting(organizationHostedJobsPageName: $organizationHostedJobsPageName, jobPostingId: $jobPostingId) { "
         "id title applicationForm { sections { title fieldEntries { ... on FormFieldEntry { id field isRequired } } } } } }")
ORG_RE = re.compile(r"^[A-Za-z0-9._-]+$")
UUID_RE = re.compile(r"^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$", re.I)
# Schema types this adapter knows how to drive. An unknown REQUIRED type parks; an unknown optional one is skipped.
KNOWN_TYPES = {"String", "Email", "Phone", "LongText", "File", "ValueSelect", "MultiValueSelect", "Boolean",
               "Date", "Number", "Location"}

RESOLVE_JS = r"""
(entries) => {
  const norm = s => (s || '').replace(/\s+/g, ' ').replace(/\*\s*$/, '').trim().toLowerCase();
  const ctrl = 'input:not([type=hidden]), textarea, button, [role=combobox]';
  const up = n => { let c = n; for (let i = 0; i < 6 && c; i++) { c = c.parentElement;
    if (c && c.querySelector(ctrl)) return c; } return null; };
  const wrappers = [...document.querySelectorAll('[data-field-path]')];
  const units = box => {   // how many distinct questions' controls the box holds
    const names = new Set();
    let n = 0;
    for (const e of box.querySelectorAll('input:not([type=hidden]), textarea, select, [role=combobox]')) {
      if (e.type === 'radio' || e.type === 'checkbox') {
        if (e.type === 'checkbox' && e.closest('[class*=yesno]')) continue;
        const k = e.type + ':' + (e.name || e.id);
        if (!names.has(k)) { names.add(k); n++; }
      } else n++;
    }
    const bt = [...box.querySelectorAll('button')].map(b => norm(b.innerText));
    if (bt.includes('yes') && bt.includes('no')) n++;
    return n;
  };
  const found = {};
  for (const e of entries) {
    let box = null;
    const own = wrappers.filter(w => w.getAttribute('data-field-path') === e.path);
    if (own.length === 1) box = own[0];
    else if (own.length === 0) {
      let anchor = null;
      const direct = [...document.querySelectorAll('[id],[name]')]
        .filter(n => n.id === e.path || n.getAttribute('name') === e.path);
      if (direct.length === 1) anchor = direct[0];
      else if (direct.length === 0) {
        const labels = [...document.querySelectorAll('label, legend')].filter(l => norm(l.innerText) === norm(e.title));
        if (labels.length === 1) anchor = labels[0];
      }
      box = anchor && up(anchor);
      if (box && (box.closest('[data-field-path]') || box.querySelector('[data-field-path]') || units(box) > 1)) box = null;
    }
    found[e.path] = box;
  }
  const uses = new Map();
  for (const b of Object.values(found)) if (b) uses.set(b, (uses.get(b) || 0) + 1);
  const out = {};
  for (const e of entries) {
    const box = found[e.path];
    const prior = box && box.getAttribute('data-autopilot-key');
    if (!box || uses.get(box) > 1 || (prior && prior !== e.path)) { out[e.path] = null; continue; }
    box.setAttribute('data-autopilot-key', e.path);
    const sel = `[data-autopilot-key="${e.path}"]`;
    const radios = box.querySelectorAll('input[type=radio]');
    const checks = box.querySelectorAll('input[type=checkbox]');
    const buttons = [...box.querySelectorAll('button')].map(b => norm(b.innerText));
    const combos = box.querySelectorAll('[role=combobox]');
    let kind, selector = sel;
    // Text-typed questions go straight to their input: a Phone box also holds an SMS-consent radio group
    // (name=communicationConsent), which must not turn the phone number into a radio question.
    const textual = ['String', 'Email', 'Phone', 'LongText', 'Number'].includes(e.type);
    if (!textual && box.querySelector('input[type=file]')) { kind = 'file'; selector = `${sel} input[type=file]`; }
    else if (textual) { kind = null; }
    else if (radios.length) { kind = 'radio'; selector = `${sel} input[type=radio]`; }
    else if (checks.length > 1) { kind = 'checkbox'; selector = `${sel} input[type=checkbox]`; }
    else if (buttons.includes('yes') && buttons.includes('no')) { kind = 'yesno'; }
    else if (checks.length === 1) { kind = 'checkbox'; selector = `${sel} input[type=checkbox]`; }
    else if (combos.length === 1) { kind = 'combobox'; selector = `${sel} [role=combobox]`; }
    else if (combos.length > 1) { out[e.path] = null; continue; }
    if (!kind) {
      const cands = [...box.querySelectorAll('textarea, input:not([type=hidden]):not([type=checkbox]):not([type=radio]):not([type=file])')];
      const wantType = {Phone: 'tel', Email: 'email', Date: 'date'}[e.type];
      const primary = cands.length === 1 ? cands[0]
        : (cands.filter(c => c.id === e.path || c.getAttribute('name') === e.path)[0]
           || (wantType && cands.filter(c => c.type === wantType).length === 1 && cands.filter(c => c.type === wantType)[0]));
      if (!primary) { out[e.path] = null; continue; }
      kind = primary.tagName === 'TEXTAREA' ? 'textarea' : 'text';
      primary.setAttribute('data-autopilot-input', e.path);
      selector = `[data-autopilot-input="${e.path}"]`;
    }
    out[e.path] = {kind, selector};
  }
  return out;
}
"""

# Which Yes/No button is pressed: "yes", "no", or "" when neither or both.
YES_NO_STATE_JS = r"""
(box) => {
  const on = o => { const b = box.querySelector(`button[data-option="${o}"]`);
    return !!b && b.getAttribute('aria-pressed') === 'true'; };
  return on('yes') === on('no') ? '' : (on('yes') ? 'yes' : 'no');
}
"""


def parse_url(url: str) -> tuple:
    """(org, posting id) from https://jobs.ashbyhq.com/<org>/<uuid>[/application]; anything else parks."""
    try:
        sp = urlsplit((url or "").strip())
        host, port = sp.hostname, sp.port
    except ValueError:
        raise Park(f"unsupported ashby url: {url}") from None
    path = sp.path[:-1] if sp.path.endswith("/") else sp.path
    segs = path.split("/")
    if (sp.scheme != "https" or host != HOST or port or sp.username or sp.password
            or len(segs) not in (3, 4) or segs[0] != "" or (len(segs) == 4 and segs[3] != "application")
            or not ORG_RE.match(segs[1]) or not UUID_RE.match(segs[2])):
        raise Park(f"unsupported ashby url: {url}")
    return segs[1], segs[2].lower()


def fetch_form(url: str) -> dict:
    org, pid = parse_url(url)
    body = json.dumps({"operationName": "ApiJobPosting", "query": QUERY,
                       "variables": {"organizationHostedJobsPageName": org, "jobPostingId": pid}}).encode()
    req = urllib.request.Request(GQL, data=body, headers={"content-type": "application/json",
                                                          "User-Agent": "Mozilla/5.0"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            data = json.load(r)
    except (urllib.error.URLError, http.client.HTTPException, TimeoutError, OSError, ValueError) as e:   # HTTPError is a URLError
        raise Transient(f"ashby schema unavailable: {e}") from e
    if not isinstance(data, dict):
        raise Transient("ashby schema unavailable: unexpected response")
    if data.get("errors"):
        raise Transient(f"ashby schema unavailable: {str(data['errors'])[:200]}")
    posting = (data.get("data") or {}).get("jobPosting")
    form = posting.get("applicationForm") if isinstance(posting, dict) else None
    if not isinstance(form, dict):
        raise Transient("ashby schema unavailable: no applicationForm in response")
    return form


def schema_fields(form: dict) -> list:
    out = []
    try:
        for sec in form.get("sections", []):
            for e in sec.get("fieldEntries", []):
                f = e.get("field") or {}
                if not f.get("path"):
                    continue
                out.append({"path": f["path"], "title": re.sub(r"\s+", " ", f.get("title", "")).strip(),
                            "type": f.get("type"), "required": bool(e.get("isRequired")),
                            "options": [v["label"] for v in f.get("selectableValues") or []]})
    except (AttributeError, KeyError, TypeError) as e:
        raise Park(f"ashby schema malformed: {e!r}") from e
    return out


@register
class Ashby(Adapter):
    name = "ashby"
    SUBMIT = 'button:has-text("Submit Application")'
    CONFIRM_TEXT = re.compile(r"successfully submitted|thanks for applying|thank you for applying", re.I)

    def __init__(self):
        self.form_fetcher = fetch_form

    def open(self, page, url: str) -> None:
        parse_url(url)
        base = url.split("?")[0].split("#")[0].rstrip("/")
        super().open(page, base if base.endswith("/application") else base + "/application")
        try:
            page.wait_for_selector("[data-field-path]", timeout=15000)
        except Exception as e:
            raise Transient("ashby form did not render") from e

    def dump(self, page, index: int) -> FormPage:
        posting_url = page.url.split("?")[0].split("#")[0].rstrip("/")
        posting_url = posting_url[:-len("/application")] if posting_url.endswith("/application") else posting_url
        spec = schema_fields(self.form_fetcher(posting_url))
        for s in spec:
            if s["type"] not in KNOWN_TYPES and s["required"]:
                raise Park(f"unsupported required ashby field type {s['type']}: {s['title']}")
        spec = [s for s in spec if s["type"] in KNOWN_TYPES]
        found = page.evaluate(RESOLVE_JS, spec)
        fields = []
        for s in spec:
            hit = found.get(s["path"])
            if not hit:
                if s["required"]:
                    raise Park(f"required question not on the page: {s['title']}")
                continue
            fields.append(Field(key=s["path"], label=s["title"], kind=hit["kind"], required=s["required"],
                                selector=hit["selector"], options=s["options"]))
        return FormPage(url=page.url, ats=self.name, index=index, fields=fields, final=True)

    def fill(self, page, form: FormPage, answers, files: dict) -> None:
        # Yes/No buttons carry no checked state the base class can read back; handle them here.
        bools = [f for f in form.fields if f.kind == "yesno" and f.key in answers.values]
        rest = FormPage(url=form.url, ats=form.ats, index=form.index, final=form.final,
                        fields=[f for f in form.fields if f not in bools])
        super().fill(page, rest, answers, files)
        for f in bools:
            self.set_yes_no(page, f, answers.values[f.key])

    def set_yes_no(self, page, f: Field, value) -> None:
        word = {True: "yes", False: "no"}.get(value) if isinstance(value, bool) else \
            {"yes": "yes", "true": "yes", "no": "no", "false": "no"}.get(_norm(value))
        if word is None:
            raise Park(f"answer for {f.label} is not yes/no: {value!r}")
        box = page.locator(f.selector).first
        box.locator(f'button[data-option="{word}"], button:text-is("{word.title()}")').first.click()
        page.wait_for_timeout(200)
        state = box.evaluate(YES_NO_STATE_JS)
        if state != word:
            self.stuck(f)

    def combobox_value(self, page, f: Field) -> str:
        """Ashby's dropdowns show the chosen value outside the input; read only this field's box, without its
        option list or labels, and report nothing while the list is still open (nothing is committed yet)."""
        return page.locator(f.selector).first.evaluate(
            r"""e => {
              if (e.getAttribute('aria-expanded') === 'true') return '';
              const box = e.closest('[data-autopilot-key]') || e.parentElement;
              const clone = box.cloneNode(true);
              clone.querySelectorAll('[role=listbox], [role=option], label, legend, [aria-hidden=true], [class*=description]')
                .forEach(n => n.remove());
              const typed = [...box.querySelectorAll('input:not([type=hidden])')].map(i => i.value).filter(Boolean);
              return (typed.join(' | ') + ' ' + (clone.textContent || '')).replace(/\s+/g, ' ').trim();
            }""")
