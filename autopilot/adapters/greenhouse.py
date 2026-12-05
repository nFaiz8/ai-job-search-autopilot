"""Greenhouse job-boards forms. Field schema from the public board API; DOM ids match API field names."""
import json
import re
import urllib.request
import urllib.error
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from autopilot.adapters import register
from autopilot.adapters.base import Adapter, Park, Transient
from autopilot.models import Field

# API field type -> DOM kinds it may refine. The DOM kind is kept; an incompatible pair is a Park.
COMPATIBLE = {"input_text": {"text", "email", "tel", "url", "number", "combobox"},
              "textarea": {"textarea", "text"},
              "input_file": {"file"},
              "multi_value_single_select": {"combobox", "select", "radio"},
              "multi_value_multi_select": {"combobox", "multiselect", "checkbox"}}
BOARD_RE = re.compile(r"^[A-Za-z0-9_-]+$")
ID_RE = re.compile(r"^\d+$")
PATH_RE = re.compile(r"^/([^/]+)/jobs/([^/]+)(?:/.*)?$")
CONFIRM_RE = re.compile(r"^https?://[^/?#]+/[^/?#]+/jobs/\d+/confirmation/?(?:[?#]|$)", re.I)


def api_url(job_url: str) -> str:
    board, job_id = board_and_id(job_url)
    return f"https://boards-api.greenhouse.io/v1/boards/{board}/jobs/{job_id}?questions=true"


def embed_url(job_url: str) -> str:
    """The standalone form. Boards hosted on a company site redirect job-boards links there (Zipline:
    zipline.com/open-roles/<id>?gh_jid=<id>, with the form in an iframe); the embed form renders on greenhouse.io."""
    board, job_id = board_and_id(job_url)
    return f"https://job-boards.greenhouse.io/embed/job_app?for={board}&token={job_id}"


def board_and_id(job_url: str) -> tuple:
    sp = urlsplit(job_url)
    host, query = (sp.hostname or "").lower(), parse_qs(sp.query)
    board = job_id = None
    if host in ("boards.greenhouse.io", "job-boards.greenhouse.io"):
        if sp.path.rstrip("/") == "/embed/job_app":
            board, job_id = (query.get("for") or [None])[0], (query.get("token") or [None])[0]
        else:
            m = PATH_RE.match(sp.path)
            if m:
                board, job_id = m.groups()
    if (board is None or job_id is None) and (host == "greenhouse.io" or host.endswith(".greenhouse.io")) \
            and query.get("gh_jid"):
        segs = [x for x in sp.path.split("/") if x]
        board = (query.get("for") or [None])[0] or (segs[0] if segs else None)
        job_id = query["gh_jid"][0]
    if not (board and job_id and BOARD_RE.match(board) and ID_RE.match(job_id)):
        raise Park(f"unsupported greenhouse url: {job_url}")
    return board, job_id


def fetch_json(url: str) -> dict:
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            data = json.load(r)
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as e:   # HTTPError is a URLError
        raise Transient(f"greenhouse schema unavailable: {e}") from e
    if not isinstance(data, dict):
        raise Transient("greenhouse schema unavailable: unexpected response")
    return data


def _questions(api: dict) -> list:
    qs = list(api.get("questions") or []) + list(api.get("location_questions") or [])
    for block in api.get("compliance") or []:
        qs.extend(block.get("questions") or [])
    demo = api.get("demographic_questions") or {}
    qs.extend(demo.get("questions") or [] if isinstance(demo, dict) else [])
    return qs


# Phone-country flags (iti__<iso>) whose country name the read-back may supply. Only what the profile answers.
FLAG_NAMES = {"us": "United States"}
# API field name -> the control's id on the React form. The location question's latitude/longitude are input_hidden
# with no control at all: the location autocomplete keeps them in its own state once a suggestion is picked.
DOM_ALIASES = {"location": "candidate-location"}


def merge_schema(fields: list, api: dict) -> list:
    by_key = {f.key: f for f in fields}
    for name, dom in DOM_ALIASES.items():
        if dom in by_key and name not in by_key:
            by_key[name] = by_key[dom]
    for q in _questions(api):
        label = re.sub(r"\s+", " ", q.get("label", "")).strip()
        required = bool(q.get("required"))
        names = [f["name"] for f in q.get("fields") or [] if f.get("type") != "input_hidden"]
        if not names and q.get("fields"):
            continue                                      # hidden-only (latitude/longitude): see DOM_ALIASES
        if required and names and not any(n in by_key for n in names):
            raise Park(f"required question not on the page: {label}")
        for af in q.get("fields") or []:
            f = by_key.get(af["name"])
            if f is None:
                continue                                  # optional/alternate API field with no control
            typ = af.get("type")
            if typ in COMPATIBLE and f.kind not in COMPATIBLE[typ]:
                raise Park(f"form control and API disagree for {label}: {f.kind} vs {typ}")
            f.label, f.required = label, required
            f.multiple = typ == "multi_value_multi_select" and f.kind == "combobox"
            options = [v["label"] for v in af.get("values") or []]
            if options:
                f.options = options
    return fields


@register
class Greenhouse(Adapter):
    name = "greenhouse"
    ROOT = "#application-form"
    SUBMIT = '#application-form button[type="submit"]'
    CONFIRM_URL = CONFIRM_RE

    def __init__(self):
        self.schema_fetcher = fetch_json

    def open(self, page, url: str) -> None:
        embed = embed_url(url)                    # validates the URL before anything is loaded
        super().open(page, url)
        host = (urlsplit(page.url).hostname or "").lower()
        if not (host == "greenhouse.io" or host.endswith(".greenhouse.io")):
            super().open(page, embed)

    def upload_registered(self, page, f, path) -> bool:
        """The React form clears the file input, uploads, then swaps the input for a chip showing the file name
        (live, 2026-10-15); the swap can take several seconds."""
        name = Path(str(path)).name
        for _ in range(20):
            if page.locator(self.ROOT).first.evaluate(
                    "(root, name) => [...root.querySelectorAll('*')].some(n => n.children.length === 0 &&"
                    " (n.textContent || '').trim() === name)", name):
                return True
            box = page.locator(f.selector)
            if box.count() and box.first.evaluate("e => !!(e.files && e.files.length >= 1)"):
                return True
            page.wait_for_timeout(500)
        return False

    def combobox_value(self, page, f) -> str:
        """react-select renders the chosen value in a sibling of the input, never in the input itself. The phone
        country picker shows only a flag and the dial code ("+1"), which many countries share: the flag's ISO code
        names the country, and an unmapped flag reads back as the bare dial code (which never matches: parks)."""
        return page.locator(f.selector).first.evaluate(
            """(e, names) => {
              const box = e.closest('[class*="select__control"]');
              if (!box) return '';
              return [...box.querySelectorAll('[class*="single-value"], [class*="multi-value__label"]')]
                .map(n => {
                  const text = (n.innerText || '').trim();
                  const flag = n.querySelector('[class*="iti__flag"]');
                  const iso = flag && [...flag.classList].map(c => c.match(/^iti__([a-z]{2})$/)).find(Boolean);
                  return iso && names[iso[1]] ? `${names[iso[1]]} ${text}` : text;
                }).filter(Boolean).join(' | ');
            }""", FLAG_NAMES)

    # A file question whose input the React form has swapped for a filename chip after the upload (live 2026-11-16:
    # park.png shows "Resume.pdf x" where the Attach buttons were). The group keeps its label id.
    UPLOAD_GROUPS_JS = """() => [...document.querySelectorAll('[role="group"][aria-labelledby^="upload-label-"]')].map(g => {
      const id = g.getAttribute('aria-labelledby'), lb = document.getElementById(id);
      return {name: id.slice('upload-label-'.length), label: ((lb && lb.innerText) || '').replace(/\\s*\\*\\s*$/, '').trim(),
              required: g.getAttribute('aria-required') === 'true', id,
              hasInput: !!g.querySelector('input[type="file"]')}; })"""

    def augment(self, page, fields: list) -> list:
        have = {f.key for f in fields}
        try:
            groups = page.evaluate(self.UPLOAD_GROUPS_JS)
        except Exception:
            groups = []
        for g in groups:
            if g["name"] not in have and not g["hasInput"]:
                fields.append(Field(key=g["name"], label=g["label"], kind="file", required=g["required"],
                                    selector=f'[aria-labelledby="{g["id"]}"]'))
        fields = merge_schema(fields, self.schema_fetcher(api_url(page.url)))
        return super().augment(page, fields)     # discovers options for API-less comboboxes (e.g. country)
