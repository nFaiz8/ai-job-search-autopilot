"""Lever hosted application forms (jobs.lever.co or EU-hosted jobs.eu.lever.co /<site>/<id>/apply)."""
import json
import re

from autopilot.adapters import register
from autopilot.adapters.base import Adapter, Park, _norm, pick_place

CARD_KEY = re.compile(r"^cards\[([^\]]+)\]\[field(\d+)\]$")
POSTING_RE = re.compile(r"^https://(jobs(?:\.eu)?\.lever\.co)/([A-Za-z0-9_.-]+)/([0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})"
                        r"(?:/apply)?/?(?:[?#].*)?$", re.I)
CONFIRM_RE = re.compile(r"^https://jobs(?:\.eu)?\.lever\.co/[^/?#]+/[0-9a-f-]+/thanks/?(?:[?#]|$)", re.I)
TEMPLATES_JS = """() => Object.fromEntries([...document.querySelectorAll('input[name$="[baseTemplate]"]')]
  .map(e => [e.name.slice(6, e.name.indexOf(']')), e.value]))"""
LOCATION_KEYS = ("location-input", "location")   # the dump keys by element id, falling back to name
LOCATION_RESULTS = ".dropdown-results .dropdown-result, .dropdown-results > *"
SELECTED_LOCATION_JS = "() => { const e = document.querySelector('#selected-location'); return e ? e.value : ''; }"
# The dump keys a control by its id when it has one; card templates name their fields cards[<id>][fieldN]. The
# university picker (a select2 <select>) carries both, so map id -> name to find it under its card key.
CARD_NAMES_JS = """() => Object.fromEntries([...document.querySelectorAll('#application-form [name^="cards["][id]')]
  .map(e => [e.id, e.name]))"""


def apply_url(url: str) -> str:
    m = POSTING_RE.match(url.strip())
    if not m:
        raise Park(f"unsupported lever url: {url}")
    return f"https://{m.group(1).lower()}/{m.group(2)}/{m.group(3)}/apply"


def parse_templates(raw: dict) -> dict:
    out = {}
    for cid, value in raw.items():
        if not value:
            continue
        try:
            tpl = json.loads(value)
        except ValueError as e:
            raise Park(f"unreadable lever question template for card {cid}: {e}") from e
        if not isinstance(tpl, dict) or not isinstance(tpl.get("fields", []), list):
            raise Park(f"unreadable lever question template for card {cid}: unexpected shape")
        out[cid] = tpl
    return out


def merge_cards(fields: list, templates: dict) -> list:
    by_key = {f.key: f for f in fields}
    for cid, tpl in templates.items():
        specs = tpl.get("fields", []) if isinstance(tpl, dict) else None
        if not isinstance(specs, list) or not all(isinstance(s, dict) for s in specs):
            raise Park(f"unreadable lever question template for card {cid}: unexpected shape")
        for i, spec in enumerate(specs):
            f = by_key.get(f"cards[{cid}][field{i}]")
            text = re.sub(r"\s+", " ", str(spec.get("text", ""))).strip()
            if f is None:
                if spec.get("required"):
                    raise Park(f"required question not on the page: {text}")
                continue
            if text:
                f.label = text
            f.required = bool(spec.get("required"))
            options = [o.get("text") for o in spec.get("options") or [] if isinstance(o, dict) and o.get("text")]
            if options:
                f.options = options
    return fields


@register
class Lever(Adapter):
    name = "lever"
    ROOT = "#application-form"
    SUBMIT = "#btn-submit"
    CONFIRM_URL = CONFIRM_RE

    def open(self, page, url: str) -> None:
        super().open(page, apply_url(url))

    def augment(self, page, fields: list) -> list:
        templates = parse_templates(page.evaluate(TEMPLATES_JS))
        names = page.evaluate(CARD_NAMES_JS)
        taken = {f.key for f in fields}
        for f in fields:
            name = names.get(f.key)
            if name and CARD_KEY.match(name) and name not in taken:
                f.key = name
        return super().augment(page, merge_cards(fields, templates))

    def fill(self, page, form, answers, files: dict) -> None:
        super().fill(page, form, answers, files)
        loc = next((f for f in form.fields if f.key in LOCATION_KEYS and f.key in answers.values), None)
        if loc is not None:
            self.pick_location(page, loc, str(answers.values[loc.key]))

    def pick_location(self, page, f, wanted: str) -> None:
        """The location box is a typeahead: typed text alone leaves the hidden selection empty and the
        submit is rejected. Choose the suggestion that matches the answer, then read the selection back."""
        # Lever's typeahead listens for keystrokes; a programmatic fill() (as the base fill does) shows no suggestions.
        box = page.locator(f.selector).first
        box.fill("")
        box.press_sequentially(wanted, delay=40)
        results = page.locator(LOCATION_RESULTS)
        try:
            results.first.wait_for(state="visible", timeout=6000)
        except Exception:
            self.stuck(f)
        texts = [_norm(t) for t in results.all_inner_texts()]
        idx = next((i for i, t in enumerate(texts) if t == _norm(wanted)), None)
        if idx is None:
            # Same place in Lever's spelling ("Springfield, NJ, United States" ~ "Springfield, NJ, USA"), or the one place
            # that extends the answer ("Zurich" -> "Zurich, Switzerland", never "Zurich Heights").
            idx = pick_place(wanted, texts)
        if idx is None:
            raise Park(f"location '{wanted}' not offered for {f.label}")
        results.nth(idx).click()
        page.wait_for_timeout(300)
        shown = _norm(page.locator(f.selector).first.input_value())
        if not page.evaluate(SELECTED_LOCATION_JS) or shown != texts[idx]:
            self.stuck(f)
