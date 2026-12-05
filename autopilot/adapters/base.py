"""Shared form machinery. ATS adapters subclass Adapter and override only what differs."""
import re
from pathlib import Path

from autopilot import candidate
from autopilot.guards import match_option
from autopilot.models import Field, FormPage
from autopilot.pdfcheck import upload_problems

DUMP_JS = r"""
(rootSel) => {
  const norm = s => (s || '').replace(/\s+/g, ' ').trim();
  const all = [];
  const walk = n => {            // document order, descending into open shadow roots
    if (n.nodeType === 1) all.push(n);
    if (n.shadowRoot) [...n.shadowRoot.children].forEach(walk);
    [...(n.children || [])].forEach(walk);
  };
  walk((rootSel && document.querySelector(rootSel)) || document.body);
  const scoped = (el, id) => { const r = el.getRootNode(); return (r && r.getElementById ? r.getElementById(id) : r && r.querySelector ? r.querySelector(`[id="${CSS.escape(id)}"]`) : null) || null; };
  const byId = id => all.find(e => e.id === id);
  const textOf = el => el ? norm(el.innerText || el.textContent) : '';
  const labelOf = el => {
    const lb = el.getAttribute('aria-labelledby');
    if (lb) { const t = norm(lb.split(/\s+/).map(i => textOf(scoped(el, i) || byId(i))).join(' ')); if (t) return t; }
    if (el.id) { const r = el.getRootNode(); const l = r && r.querySelectorAll ? [...r.querySelectorAll('label')].find(e => e.htmlFor === el.id)
        : all.find(e => e.tagName === 'LABEL' && e.htmlFor === el.id); if (l) return textOf(l); }   // ids repeat across shadow roots: same root only
    const wrap = el.closest('label'); if (wrap) return textOf(wrap);
    if (el.getAttribute('aria-label')) return norm(el.getAttribute('aria-label'));
    return norm(el.getAttribute('placeholder') || el.name || el.id);
  };
  const questionOf = el => {
    const fs = el.closest('fieldset');
    if (fs) { const lg = fs.querySelector('legend'); if (lg) return textOf(lg); }
    const q = el.closest('[class*="question"],[class*="field"],[data-automation-id^="formField"],li');
    if (q) { const l = q.querySelector('legend, [class*="label"], [class*="text"], label'); if (l) return textOf(l); }
    return labelOf(el);
  };
  const ancestorsShown = el => { for (let p = el.parentElement || (el.getRootNode() && el.getRootNode().host); p;
      p = p.parentElement || (p.getRootNode() && p.getRootNode().host)) if (getComputedStyle(p).display === 'none') return false; return true; };
  // File inputs are usually visually hidden behind a styled button, but a file input in a hidden step is not on this page.
  const visible = el => el.type === 'file' ? ancestorsShown(el) : !!(el.offsetWidth || el.offsetHeight || el.getClientRects().length);
  const starred = t => /[*✱]\s*$/.test(t) || /\brequired\s*$/i.test(t);   // Workday: "Country select one required"
  const clean = t => t.replace(/\s*(select one)?\s*required\s*$/i, '').replace(/\s*[*✱]\s*$/, '').trim();
  const q = s => s.replace(/"/g, '\\"');
  const out = [], groups = {};
  let seq = Math.max(0, ...all.map(e => parseInt((e.getAttribute('data-autopilot-key') || 'ap-0').slice(3)) || 0));
  const count = (attr, v) => all.filter(e => e.getAttribute(attr) === v).length;
  for (const el of all) {
    const tag = el.tagName;
    if (!['INPUT', 'SELECT', 'TEXTAREA', 'BUTTON'].includes(tag)) continue;
    // A select2 widget (Lever's university picker) hides its native <select> with aria-hidden but keeps it 1px and
    // live: setting that select is how the widget is driven, so it stays in the dump.
    const select2 = tag === 'SELECT' && el.classList.contains('select2-hidden-accessible');
    if (el.disabled || (el.getAttribute('aria-hidden') === 'true' && !select2) || el.closest('[data-autopilot-skip]')) continue;
    const type = (el.getAttribute('type') || '').toLowerCase();
    if (['hidden', 'submit', 'reset', 'image', 'button'].includes(type) && tag === 'INPUT') continue;
    if (tag === 'BUTTON' && el.getAttribute('aria-haspopup') !== 'listbox') continue;
    if (!visible(el)) continue;
    if (type === 'radio' || type === 'checkbox') {
      const name = el.name || el.id; if (!name) continue;
      const g = groups[name] || (groups[name] = {key: name, label: questionOf(el), kind: type, required: false,
        selector: `input[type="${type}"][name="${CSS.escape(name)}"]`, options: [], max_length: null});
      g.options.push(labelOf(el) || el.value);
      g.required = g.required || el.required || el.getAttribute('aria-required') === 'true';
      continue;
    }
    // Selector must match exactly one element. Ids repeat inside web components, so fall back to tagging.
    let key, selector;
    if (el.getAttribute('data-autopilot-key')) { key = el.getAttribute('data-autopilot-key'); selector = `[data-autopilot-key="${key}"]`; }
    else if (el.id && count('id', el.id) === 1) { key = el.id; selector = `[id="${CSS.escape(el.id)}"]`; }
    else if (el.name && count('name', el.name) === 1) { key = el.name; selector = `[name="${CSS.escape(el.name)}"]`; }
    else { key = 'ap-' + (++seq); el.setAttribute('data-autopilot-key', key); selector = `[data-autopilot-key="${key}"]`; }
    const label = labelOf(el);
    let kind = tag === 'SELECT' ? (el.multiple ? 'multiselect' : 'select')
      : tag === 'TEXTAREA' ? 'textarea'
      : (tag === 'BUTTON' || el.getAttribute('role') === 'combobox') ? 'combobox' : (type || 'text');
    if (!['text', 'textarea', 'email', 'tel', 'url', 'number', 'date', 'file', 'select', 'multiselect', 'combobox'].includes(kind)) kind = 'text';
    const f = {key, label: clean(label), kind,
      required: el.required || el.getAttribute('aria-required') === 'true' || starred(label),
      selector, options: [],
      max_length: el.maxLength > 0 ? el.maxLength : null};
    if (tag === 'SELECT') f.options = [...el.options].filter(o => o.value !== '').map(o => norm(o.textContent));
    out.push(f);
  }
  for (const g of Object.values(groups)) {
    g.required = g.required || starred(g.label);
    g.label = clean(g.label);
    if (g.kind === 'checkbox' && g.options.length === 1) g.options = [];
    out.push(g);
  }
  return out;
}
"""

SEARCH_PAGE_CAP = 100      # a typeahead returns at most this many choices; a dropdown that shows exactly this many is truncated

# Searchable questions with a preference chain (answer-rules.md "Education and status"): label -> the choices to try,
# in order, as (text to type, required words in the offered option or None). The first one the list offers wins.
OTHER = "Other"
SCHOOL_LABEL = re.compile(r"^\s*(school|university|college)\b", re.I)


def school_chain() -> list:
    """The school preference chain from profile.json candidate.school_aliases ([name, required words or null], most
    preferred first) plus "Other" last. [] when the profile gives no aliases (a school answer is then typed as is)."""
    out = []
    for item in candidate.get().get("school_aliases") or []:
        if isinstance(item, str):
            item = [item, None]
        if isinstance(item, (list, tuple)) and item and isinstance(item[0], str) and item[0].strip():
            out.append((item[0], item[1] if len(item) > 1 and isinstance(item[1], str) else None))
    return out + [(OTHER, None)] if out else []


def _tokens(s: str) -> frozenset:
    return frozenset(re.findall(r"[a-z0-9]+", s.lower()))
OTHER_FREE_TEXT = re.compile(r"other.*(school|university|college)|(school|university|college).*other|please specify|"
                             r"if other", re.I)

# Click the radios/checkboxes in a group whose label or value matches one of `wanted`.
CHOOSE_JS = r"""
([selector, wanted]) => {
  const norm = s => (s || '').replace(/\s+/g, ' ').trim().toLowerCase();
  const want = new Set(wanted.map(norm).filter(Boolean));
  const deep = (root, acc = []) => {        // querySelectorAll that descends into open shadow roots
    acc.push(...root.querySelectorAll(selector));
    for (const e of root.querySelectorAll('*')) if (e.shadowRoot) deep(e.shadowRoot, acc);
    return acc;
  };
  const labelOf = el => {
    if (el.id) { const l = el.getRootNode().querySelector(`label[for="${CSS.escape(el.id)}"]`); if (l) return l.innerText; }
    const w = el.closest('label'); return w ? w.innerText : el.value;
  };
  let hit = 0;
  for (const el of deep(document)) {
    const lab = norm(labelOf(el)), val = norm(el.value);   // an empty label/value never matches
    const on = (!!lab && want.has(lab)) || (!!val && want.has(val));
    if (on !== el.checked) el.click();
    if (on) hit++;
  }
  return hit;
}
"""

# Labels of the checked elements in a group, for read-back after CHOOSE_JS.
CHECKED_JS = r"""
(selector) => {
  const deep = (root, acc = []) => {
    acc.push(...root.querySelectorAll(selector));
    for (const e of root.querySelectorAll('*')) if (e.shadowRoot) deep(e.shadowRoot, acc);
    return acc;
  };
  const labelOf = el => {
    if (el.id) { const l = el.getRootNode().querySelector(`label[for="${CSS.escape(el.id)}"]`); if (l) return l.innerText; }
    const w = el.closest('label'); return w ? w.innerText : '';
  };
  return deep(document).filter(e => e.checked).map(e => [labelOf(e), e.value]);
}
"""

# Text that proves a human must step in, taken from visible labels/headings only (not the whole posting).
MFA_JS = r"""
() => {
  const vis = e => !!(e.offsetWidth || e.offsetHeight || e.getClientRects().length);
  const out = [];
  const codeLike = c => !!c && (c.getAttribute('autocomplete') === 'one-time-code' || c.getAttribute('inputmode') === 'numeric'
    || (c.maxLength > 0 && c.maxLength <= 10) || /code|otp|token|verif|passcode/i.test((c.name || '') + ' ' + (c.id || '')));
  for (const e of document.querySelectorAll('h1,h2,h3,legend')) if (vis(e)) out.push(e.innerText);
  for (const e of document.querySelectorAll('label')) if (vis(e) && codeLike(e.control)) out.push(e.innerText);
  for (const e of document.querySelectorAll('input,textarea'))
    if (vis(e)) out.push(e.getAttribute('placeholder') || '', e.getAttribute('aria-label') || '');
  return out;
}
"""
MFA_RE = re.compile(r"verification code|security code|two-factor|2-step verification|one-time (pass)?code", re.I)
CLOUDFLARE_RE = re.compile(r"just a moment|checking your browser|verify you are human", re.I)


CF_ELEMENTS = '#challenge-form, #challenge-running, .cf-browser-verification, [id^="cf-chl"]'
DATE_RE = re.compile(r"^\s*\d{1,4}[-/.]\d{1,2}[-/.]\d{1,4}\s*$")


def _digits(t) -> str:
    return re.sub(r"\D", "", str(t))


def _date_forms(t) -> set:
    parts = re.findall(r"\d+", str(t))
    if len(parts) != 3:
        return set()
    a, b, c = parts
    if len(a) == 4:                       # YYYY-MM-DD
        y, m, d = a, b, c
        return {(y, m.zfill(2), d.zfill(2))}
    y = c
    return {(y, a.zfill(2), b.zfill(2)), (y, b.zfill(2), a.zfill(2))}   # MM/DD/YYYY or DD/MM/YYYY


def text_matches(typ: str, answer, shown) -> bool:
    """Read-back comparison for text-like inputs, tolerant of masks and reformatting only."""
    if _norm(answer) == _norm(shown):
        return True
    typ = (typ or "").lower()
    if typ == "tel":
        da = _digits(answer)
        return bool(da) and _digits(shown).endswith(da)
    if typ == "number":
        try:
            return float(str(answer)) == float(str(shown))
        except ValueError:
            return False
    if typ in ("date", "month") or DATE_RE.match(str(answer)):
        fa, fs = _date_forms(answer), _date_forms(shown)
        return bool(fa and fs and fa & fs) or (bool(_digits(answer)) and _digits(answer) == _digits(shown))
    return False


def _norm(t) -> str:
    return re.sub(r"\s+", " ", str(t)).strip().casefold()


def _loose(t) -> str:
    """Case, punctuation and spacing ignored: "State University - Main Campus" == "State University-Main Campus"."""
    return re.sub(r"[^a-z0-9]+", " ", str(t).casefold()).strip()


US_STATES = {
    "alabama": "al", "alaska": "ak", "arizona": "az", "arkansas": "ar", "california": "ca", "colorado": "co",
    "connecticut": "ct", "delaware": "de", "district of columbia": "dc", "florida": "fl", "georgia": "ga",
    "hawaii": "hi", "idaho": "id", "illinois": "il", "indiana": "in", "iowa": "ia", "kansas": "ks", "kentucky": "ky",
    "louisiana": "la", "maine": "me", "maryland": "md", "massachusetts": "ma", "michigan": "mi", "minnesota": "mn",
    "mississippi": "ms", "missouri": "mo", "montana": "mt", "nebraska": "ne", "nevada": "nv", "new hampshire": "nh",
    "new jersey": "nj", "new mexico": "nm", "new york": "ny", "north carolina": "nc", "north dakota": "nd",
    "ohio": "oh", "oklahoma": "ok", "oregon": "or", "pennsylvania": "pa", "rhode island": "ri",
    "south carolina": "sc", "south dakota": "sd", "tennessee": "tn", "texas": "tx", "utah": "ut", "vermont": "vt",
    "virginia": "va", "washington": "wa", "west virginia": "wv", "wisconsin": "wi", "wyoming": "wy",
}
US_COUNTRY = {"united states", "united states of america", "usa", "us", "u.s.", "u.s.a.", "u.s.a"}


MUNICIPALITY = re.compile(r"^(?:township|city|borough|town|village) of |"
                          r" (?:township|twp\.?|borough|city|town|village)$")


def place_key(text) -> tuple:
    """A place name as comparable parts: "Springfield, New Jersey, United States", "Springfield Township, NJ, USA" and
    "Township of Springfield, NJ" all start ("springfield", "nj", ...)."""
    parts = [p.strip() for p in _norm(text).split(",") if p.strip()]
    if parts:
        parts[0] = MUNICIPALITY.sub("", parts[0]).strip() or parts[0]
    return tuple("usa" if p in US_COUNTRY else US_STATES.get(p, p) for p in parts)


def pick_place(wanted, offered: list):
    """Index of the suggestion naming the wanted place: an exact match, else the only suggestion that extends it
    ("Springfield, NJ" -> "Springfield, NJ, USA"). None when absent or ambiguous."""
    want, keys = place_key(wanted), [place_key(o) for o in offered]
    if not want:
        return None
    exact = [i for i, k in enumerate(keys) if k == want]
    if exact:
        return exact[0]                        # several spellings of the one place (Township of X / X Township)
    longer = [i for i, k in enumerate(keys) if k[:len(want)] == want]
    return longer[0] if longer and len({keys[i] for i in longer}) == 1 else None


class Park(Exception):
    """Stop work on this job and leave it for the candidate, with a reason for the digest."""


class Transient(Park):
    """An infrastructure failure before any click (schema API down, page load timeout, form never rendered).
    The pipeline records no tracker row and retries the job on a later run (as an error, up to 3 attempts)."""


CAPTCHA_CHALLENGE = ('iframe[src*="recaptcha/api2/bframe"], iframe[src*="recaptcha/enterprise/bframe"], '
                     'iframe[src*="hcaptcha.com"][src*="frame=challenge"], iframe[title*="challenge" i]')


class Adapter:
    name = "base"
    ROOT: str | None = None
    deps: dict = {}      # set by the pipeline: {"accounts": Accounts, "find_link": callable, "profile": dict}
    SUBMIT = 'button[type="submit"]'
    CONFIRM_TEXT = re.compile(r"thank you for (applying|your application)|your application has been (submitted|received)"
                              r"|application (submitted|received)[.!]", re.I)
    CONFIRM_URL: re.Pattern | None = None
    # True when the last page of a multi-page form may legitimately show no fields (a read-only Review step).
    final_page_may_be_empty = False

    # ---- navigation -------------------------------------------------
    def open(self, page, url: str) -> None:
        try:
            page.goto(url, wait_until="domcontentloaded")
        except Exception as e:  # noqa: BLE001 - playwright's TimeoutError is not importable without playwright
            if "timeout" in type(e).__name__.lower():
                raise Transient(f"page load timed out: {url}") from e
            raise
        page.wait_for_timeout(1500)

    def prepare_page(self, page, ctx: dict) -> None:
        return None

    def is_final(self, page) -> bool:
        return True

    def next_page(self, page) -> None:
        raise NotImplementedError(f"{self.name} forms are single-page")

    # ---- reading ----------------------------------------------------
    def dump(self, page, index: int) -> FormPage:
        raw = page.evaluate(DUMP_JS, self.ROOT)
        fields = self.augment(page, [Field.from_dict(f) for f in raw])
        return FormPage(url=page.url, ats=self.name, index=index, fields=fields, final=self.is_final(page))

    def augment(self, page, fields: list) -> list:
        """Fill in options for comboboxes that only render them when opened. A list that hits the page cap is a
        search-as-you-type select showing only its first page of choices (Greenhouse School: exactly 100,
        alphabetical): mark it searchable and drop the partial list, so the answer is typed and verified at fill time."""
        for f in fields:
            if f.kind == "combobox" and not f.options:
                f.options = self.discover_options(page, f)
                if len(f.options) >= SEARCH_PAGE_CAP:
                    f.searchable, f.options = True, []
        return fields

    @staticmethod
    def options_of(page, box):
        """The options of THIS combobox: its aria-controls listbox when it names one, else only visible options.
        A page can hold other listboxes (Greenhouse keeps the phone-country picker's 244 options in the DOM)."""
        controls = box.get_attribute("aria-controls")
        if controls:
            return page.locator(f'[id="{controls}"] [role="option"]')
        return page.locator('[role="option"]:visible')

    def discover_options(self, page, f: Field) -> list:
        try:
            box = page.locator(f.selector).first
            box.click()
            page.wait_for_timeout(400)
            texts = self.options_of(page, box).all_inner_texts()
            page.keyboard.press("Escape")
            return [re.sub(r"\s+", " ", t).strip() for t in texts if t.strip()]
        except Exception:
            return []

    # ---- writing ----------------------------------------------------
    def pick(self, f: Field, x) -> str:
        m = match_option(f.options, x)
        if m is None:
            raise Park(f"no offered option matches the answer for {f.label}")
        return m

    def stuck(self, f: Field):
        raise Park(f"value did not stick for {f.label}")

    def fill(self, page, form: FormPage, answers, files: dict) -> None:
        # Files first: Lever/Ashby/Workday parse the resume and autofill text fields, which would
        # overwrite answers typed before the upload.
        todo = [f for f in form.fields if f.key in answers.values]
        uploads = [f for f in todo if f.kind == "file"]
        for f in uploads:
            if answers.values[f.key] not in files:
                raise Park(f"no file to upload for {answers.values[f.key]}: {f.label}")
        for f in uploads:
            page.locator(f.selector).first.set_input_files(files[answers.values[f.key]])
        if uploads:
            page.wait_for_timeout(3000)
        for f in uploads:
            if not self.upload_registered(page, f, files[answers.values[f.key]]):
                self.stuck(f)
        for f in todo:
            v = answers.values[f.key]
            loc = page.locator(f.selector)
            if f.kind == "file":
                continue
            elif f.kind == "select":
                target = self.pick(f, v)
                loc.first.select_option(label=target)
                got = loc.first.evaluate("e => [...e.selectedOptions].map(o => o.textContent)")
                if [_norm(g) for g in got] != [_norm(target)]:
                    self.stuck(f)
            elif f.kind == "multiselect":
                targets = [self.pick(f, x) for x in (v if isinstance(v, list) else [v])]
                loc.first.select_option(label=targets)
                got = loc.first.evaluate("e => [...e.selectedOptions].map(o => o.textContent)")
                if sorted(_norm(g) for g in got) != sorted(_norm(t) for t in targets):
                    self.stuck(f)
            elif f.kind in ("radio", "checkbox") and f.options:
                wanted = [self.pick(f, x) for x in (v if isinstance(v, list) else [v])]
                if page.evaluate(CHOOSE_JS, [f.selector, wanted]) != len(wanted):
                    raise Park(f"could not select {wanted} for {f.label}")
                checked = page.evaluate(CHECKED_JS, f.selector)
                want = {_norm(w) for w in wanted}
                if len(checked) != len(wanted) or any(
                        _norm(lab) not in want and _norm(val) not in want for lab, val in checked):
                    self.stuck(f)
            elif f.kind == "yesno":
                raise Park(f"{self.name} has no yes/no driver for {f.label}")   # adapters that emit yesno fill it
            elif f.kind in ("checkbox", "boolean"):
                self.set_boolean(page, f, bool(v))
                if bool(loc.first.is_checked()) != bool(v):
                    self.stuck(f)
            elif f.kind == "combobox":
                vals = v if isinstance(v, list) else [v]
                self.choose_combobox(page, f, vals)
                shown = _norm(self.combobox_value(page, f))
                for x in vals:
                    if f.searchable:     # read back what was actually clicked, not what was asked for
                        t = _norm(self.chosen.get(f.key, ""))
                        if not shown or not t or t not in shown:
                            self.stuck(f)
                        continue
                    t = _norm(self.pick(f, x) if f.options else x)
                    if not shown or (t not in shown and (f.options or pick_place(x, [shown]) != 0)):
                        self.stuck(f)
            else:
                loc.first.fill(str(v))
                if not text_matches(loc.first.get_attribute("type"), v, loc.first.input_value()):
                    self.stuck(f)

    def upload_registered(self, page, f: Field, path) -> bool:
        return bool(page.locator(f.selector).first.evaluate("e => e.files && e.files.length >= 1"))

    def set_boolean(self, page, f: Field, value: bool) -> None:
        page.locator(f.selector).first.set_checked(value, force=True)

    def combobox_value(self, page, f: Field) -> str:
        """What the combobox currently displays. Adapters override for custom widgets."""
        return page.locator(f.selector).first.evaluate(
            """e => {
              if ((e.tagName === 'INPUT' || e.tagName === 'TEXTAREA') && e.value) return e.value;
              return (e.innerText || '').trim() || (e.parentElement ? e.parentElement.innerText : '');
            }""")

    # ---- search-as-you-type selects ----------------------------------
    @staticmethod
    def search_chain(f: Field, value) -> list:
        """The (query, required words) choices to try for a searchable field: the rule's fallback chain when the
        answer is one of its names, else just the answered value."""
        text = str(value)
        chain = school_chain()
        if chain and SCHOOL_LABEL.search(f.label or ""):
            words = _tokens(text)
            names = [_tokens(q) for q, _ in chain if q != OTHER]
            if words and (_loose(text) in {_loose(q) for q, _ in chain} or any(words <= n or n <= words for n in names if n)):
                return chain
        return [(text, None)]

    @staticmethod
    def match_search_option(texts: list, query: str, words=None):
        """Index of the offered option for a typed query: exact (ignoring case and punctuation), else the only option
        containing it (and the required words). None when absent or ambiguous; never a loose near-miss."""
        want = _loose(query)
        exact = [i for i, t in enumerate(texts) if _loose(t) == want]
        if exact:
            return exact[0]
        near = [i for i, t in enumerate(texts) if want in _loose(t) and (not words or words in _loose(t))]
        return near[0] if len(near) == 1 else None

    def choose_searchable(self, page, f: Field, value) -> str:
        if "chosen" not in self.__dict__:
            self.chosen = {}                          # searchable field key -> the option text last clicked
        self.chosen.pop(f.key, None)
        box = page.locator(f.selector).first
        chain = self.search_chain(f, value)
        tried = set()
        for query, words in chain:
            if (_loose(query), words) in tried:          # "X-Y" and "X - Y" are one search
                continue
            tried.add((_loose(query), words))
            box.click()
            box.fill("")
            box.press_sequentially(query, delay=30)
            idx, texts, prev = None, [], None
            for n in range(12):                       # the endpoint is async: wait for results, up to ~6s
                page.wait_for_timeout(500)
                opts = self.options_of(page, box)
                raw = [re.sub(r"\s+", " ", t).strip() for t in opts.all_inner_texts()]
                texts = [t for t in raw if t and not re.match(r"(loading|no options|searching)", t, re.I)]
                idx = self.match_search_option(texts, query, words)
                if idx is not None:
                    break
                if raw == prev and (texts or n >= 4 or any(re.match(r"no options", t, re.I) for t in raw)):
                    break                              # results settled and none is the one wanted
                prev = raw
            if idx is None:
                continue
            chosen = texts[idx]
            opts.nth(idx).click()
            self.chosen[f.key] = chosen
            if query == OTHER:
                school = candidate.get().get("current_school") or (chain[0][0] if chain[0][0] != OTHER else None)
                if not school:
                    raise Park(f"'Other' chosen for {f.label} but profile.json candidate.current_school is empty")
                self.fill_other_free_text(page, f, school)
            return chosen
        box.fill("")
        page.keyboard.press("Escape")
        raise Park(f"none of {[q for q, _ in chain]} is offered by the search for {f.label}")

    def fill_other_free_text(self, page, f: Field, text: str) -> None:
        """After choosing "Other", the form shows a free-text field for the school: fill it, or Park."""
        page.wait_for_timeout(500)
        for el in page.locator('input[type="text"]:visible, input:not([type]):visible, textarea:visible').all():
            if el.get_attribute("role") == "combobox" or el.evaluate("e => e.id") == f.key:
                continue
            ident = " ".join(filter(None, [el.get_attribute("aria-label"), el.get_attribute("placeholder"),
                                           el.get_attribute("name"), el.get_attribute("id"),
                                           el.evaluate("e => (e.labels && e.labels[0] ? e.labels[0].innerText : '')")]))
            if OTHER_FREE_TEXT.search(ident):
                el.fill(text)
                if el.input_value().strip() != text:
                    self.stuck(f)
                return
        raise Park(f"'Other' chosen for {f.label} but no free-text school field appeared")

    def choose_combobox(self, page, f: Field, values: list) -> None:
        if f.searchable:
            for v in values:
                self.choose_searchable(page, f, v)
            return
        for v in values:
            target = self.pick(f, v) if f.options else str(v)
            box = page.locator(f.selector).first
            box.click()
            if box.evaluate("e => e.tagName") == "INPUT":
                box.fill(target)
            page.wait_for_timeout(500)
            opts = self.options_of(page, box)
            texts = [_norm(t) for t in opts.all_inner_texts()]
            if not texts and not f.options and "," in target and box.evaluate("e => e.tagName") == "INPUT":
                # A place search that ignores programmatic input and matches city names only (Greenhouse, live
                # 2026-10-15): type the city key by key, then pick the suggestion naming the same place.
                box.fill("")
                box.press_sequentially(target.split(",")[0].strip(), delay=40)
                page.wait_for_timeout(1500)
                texts = [_norm(t) for t in opts.all_inner_texts()]
            idx = next((i for i, t in enumerate(texts) if t == _norm(target)), None)   # exact only
            if idx is None and not f.options:      # a free typeahead (a place search) offers its own spelling
                idx = pick_place(target, texts)
            if idx is None:
                raise Park(f"option '{target}' not offered for {f.label}")
            opts.nth(idx).click()

    # ---- submit -----------------------------------------------------
    def pre_click_check(self, page) -> None:
        """Last adapter check before the submit marker is written. Raise Park to stop: nothing is clicked."""
        return None

    def submit(self, page) -> None:
        page.locator(self.SUBMIT).first.click()

    def confirmed(self, page) -> bool:
        if self.CONFIRM_URL and self.CONFIRM_URL.search(page.url):
            return True
        try:
            if not self.CONFIRM_TEXT.search(page.inner_text("body")):
                return False
            # A banner next to a still-visible form is not a confirmation.
            for sel in (self.ROOT, self.SUBMIT):
                if sel and page.locator(sel).first.is_visible():
                    return False
            return True
        except Exception:
            return False

    def blockers(self, page) -> list:
        out = []
        for fr in page.locator(CAPTCHA_CHALLENGE).all():
            if fr.is_visible() and (fr.bounding_box() or {}).get("height", 0) > 50:
                out.append("visible CAPTCHA challenge")
                break
        for fr in page.locator('iframe[src*="recaptcha"][src*="anchor"]').all():
            src = fr.get_attribute("src") or ""
            box = fr.bounding_box() or {}
            if (fr.is_visible() and box.get("width", 0) > 0 and box.get("height", 0) > 0
                    and "size=invisible" not in src and not fr.evaluate("e => !!e.closest('.grecaptcha-badge')")):
                out.append("visible reCAPTCHA checkbox")
                break
        for fr in page.locator('iframe[src*="challenges.cloudflare.com"]').all():
            box = fr.bounding_box() or {}
            if fr.is_visible() and box.get("width", 0) > 0 and box.get("height", 0) > 0:
                out.append("visible Turnstile challenge")
                break
        body = ""
        try:
            body = page.inner_text("body")
        except Exception:
            pass
        try:
            title = page.title()
        except Exception:
            title = ""
        form_visible = any(sel and page.locator(sel).first.is_visible() for sel in (self.ROOT, self.SUBMIT))
        if (title.strip().lower().startswith("just a moment") or page.locator(CF_ELEMENTS).count()
                or (CLOUDFLARE_RE.search(body) and len(body) < 1500 and not form_visible)):
            out.append("Cloudflare interstitial")
        try:
            texts = page.evaluate(MFA_JS)
        except Exception:
            texts = []
        if any(MFA_RE.search(t or "") for t in texts):
            out.append("MFA / verification code prompt")
        if self.name != "workday" and page.locator('input[type="password"]:visible').count():
            out.append("login wall (password field on an account-free ATS)")
        return out

    def field_errors(self, page) -> list:
        errs = page.locator('[aria-invalid="true"]:visible, [role="alert"]:visible')
        return [t.strip() for t in errs.all_inner_texts() if t.strip()][:10]


def files_for(root: Path, draft: dict, pdf_text=None) -> dict:
    """The upload paths, each re-checked right before use (real PDF, text carries the application email)."""
    files = {"@cv": Path(root) / draft["cv_pdf"]}
    if draft.get("cover_pdf"):                 # no cover letter drafted: "@cover" is absent, so it can never upload
        files["@cover"] = Path(root) / draft["cover_pdf"]
    problems = [p for f in files.values() for p in upload_problems(f, pdf_text)]
    if problems:
        raise Park("upload check failed: " + "; ".join(problems))
    return {k: str(v) for k, v in files.items()}
