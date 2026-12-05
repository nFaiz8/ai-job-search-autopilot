"""Spec section 3.1: every check must pass or the job is parked with the returned reasons."""
import re

from autopilot import candidate
from autopilot.ats import posting_id
from autopilot.caps import company_cap_ok, daily_cap_ok
from autopilot.ledger import norm_url

CHOICE = {"select", "radio"}
MULTI = {"multiselect", "checkbox"}
TEXT = {"text", "textarea", "email", "tel", "url", "number", "date"}
FILE_TOKENS = {"@cv", "@cover"}
YES_NO_WORDS = {"yes", "no", "true", "false"}
# Placeholder option text ("Select...", "-- Select --", "Choose one", ""). The lookahead, not \b,
# ends the word: \b does not sit between "--" and a following space.
PLACEHOLDER = re.compile(r"^[(\[]?\s*(?:select|choose|pick|make a selection|please select|please choose|--|—|-)(?!\w)")


def _n(s: str) -> str:
    return re.sub(r"\s+", " ", str(s)).strip().casefold()


def _is_placeholder(option: str) -> bool:
    n = _n(option)
    return n == "" or PLACEHOLDER.match(n) is not None


def match_option(options: list, value: str) -> str | None:
    target = _n(value)
    hit = next((o for o in options if _n(o) == target), None)
    return None if hit is None or _is_placeholder(hit) else hit


def _empty(v) -> bool:
    return v is None or (isinstance(v, str) and v.strip() == "") or v == []


def _as_list(v) -> list:
    return v if isinstance(v, list) else [v]


# ---- the candidate's hard answer rules (CLAUDE.md, answer-rules.md), enforced here as well as in the prompt ----
GPA_LABEL = re.compile(r"\bGPA\b|grade point", re.I)
NOTE_LABEL = re.compile(r"note|comment|explain|explanation|additional|context", re.I)
def _gpa_rule():
    """(answer, max, note) from profile.json candidate.gpa; None (no GPA rule) when the profile gives no answer."""
    g = candidate.get().get("gpa")
    if not isinstance(g, dict) or not isinstance(g.get("answer"), str) or not g["answer"].strip():
        return None
    mx = g.get("max")
    note = g.get("note")
    return (g["answer"].strip(), float(mx) if isinstance(mx, (int, float)) else 2.5,
            note.strip() if isinstance(note, str) and note.strip() else None)


def _not_yet_admitted() -> list:
    names = candidate.get().get("not_yet_admitted")
    return [n.strip() for n in names if isinstance(n, str) and n.strip()] if isinstance(names, list) else []


def _name_re(names: list):
    return "|".join(rf"(?<!\w){re.escape(n)}(?!\w)" for n in names)


CURRENT_SCHOOL = re.compile(r"current(ly)?\b.{0,30}(school|university|college|institution)"
                            r"|(school|university|college).{0,20}(attending|enrolled)", re.I)
_NUM = r"\d+(?:\.\d+)?"


def _gpa_band_ok(option: str, cap: float = 2.5) -> bool:
    """True only for a band that lies entirely below cap (for a cap of 2.5: "<2.5", "2.0-2.49"). Unparseable: False."""
    t = _n(option)
    if re.search(r"\+|above|higher|greater|more than|\bover\b|>|at least|or better|minimum", t):
        return False
    m = re.search(rf"(?:below|under|less than|lower than|<)\s*({_NUM})", t)
    if m:
        return float(m.group(1)) <= cap
    m = re.search(rf"({_NUM})\s*(?:-|–|—|to)\s*({_NUM})", t)
    if m:
        return float(m.group(2)) < cap
    nums = re.findall(_NUM, t)
    return len(nums) == 1 and float(nums[0]) < cap


def _gpa_text_ok(f, v: str, answer: str, note) -> bool:
    if v.strip() == answer:
        return True
    if note is None or (f.kind != "textarea" and not NOTE_LABEL.search(f.label or "")):
        return False
    flat = re.sub(r"\s+", " ", v).strip()
    if note not in flat:
        return False
    rest = flat.replace(note, "", 1).strip(" .;:-")
    return rest in ("", answer)


def rule_violations(page, answers) -> list:
    """Answers that break a hard rule: GitHub never; LinkedIn only when required; GPA only as the profile's
    candidate.gpa answer (or its note in a note field, or a band entirely below its max) when the profile has one;
    never claim admission/enrollment at a candidate.not_yet_admitted school."""
    probs = []
    gpa_rule = _gpa_rule()
    admitted = _not_yet_admitted()
    claim = name = None
    if admitted:
        names = _name_re(admitted)
        claim = re.compile(rf"admitted to (?:{names})|(?:{names}) admit|enrolled at (?:{names})"
                           rf"|currently (?:attending|enrolled).{{0,20}}(?:{names})", re.I)
        name = re.compile(names, re.I)
    for f in page.fields:
        v = answers.values.get(f.key)
        if _empty(v):
            continue
        texts = [x for x in _as_list(v) if isinstance(x, str)]
        if any("github.com" in x.lower() for x in texts):
            probs.append(f"GitHub is never given: {f.label}")
        if not f.required and any("linkedin.com" in x.lower() for x in texts):
            probs.append(f"LinkedIn only where the form requires it: {f.label}")
        if claim and any(claim.search(x) for x in texts):
            probs.append(f"never claim admission or enrollment at {admitted[0]}: {f.label}")
        elif name and CURRENT_SCHOOL.search(f.label or "") and any(name.search(x) for x in texts):
            probs.append(f"{admitted[0]} is not the current school: {f.label}")
        if gpa_rule and GPA_LABEL.search(f.label or "") and f.kind != "file":
            answer, cap, note = gpa_rule
            choice = f.kind in CHOICE or f.kind in MULTI or (f.kind == "combobox" and f.options)
            if choice and f.options:
                ok = bool(texts) and len(texts) == len(_as_list(v)) and all(_gpa_band_ok(x, cap) for x in texts)
            elif f.kind in TEXT or f.kind == "combobox":
                ok = isinstance(v, str) and _gpa_text_ok(f, v, answer, note)
            else:
                ok = False                          # yes/no or tick boxes about GPA: never answered automatically
            if not ok:
                probs.append(f"GPA answer must be '{answer}' or a band below {cap:g}: {f.label}")
    return probs


def validate_answers(page, answers, has_cover: bool = True) -> list:
    probs, by_key = [], {f.key: f for f in page.fields}
    for k in answers.values:
        if k not in by_key:
            probs.append(f"answer for a field not on the form: {k}")
    for f in page.fields:
        v = answers.values.get(f.key)
        if f.key in answers.unknown or _empty(v):
            if f.required:
                why = "unknown" if f.key in answers.unknown else "missing"
                probs.append(f"{why} required field: {f.label}")
            continue
        if f.kind == "combobox" and f.searchable:
            # Search-as-you-type: only its first page was dumped, so the answer can't be checked against options.
            # The adapter types it, picks the matching result and reads it back (Park when nothing matches).
            vals = _as_list(v)
            if not vals or any(not isinstance(x, str) or not x.strip() for x in vals):
                probs.append(f"expected text for: {f.label}")
        elif f.kind == "combobox" and f.options and f.multiple:
            vals = _as_list(v)
            bad = [x for x in vals if not isinstance(x, str) or match_option(f.options, x) is None]
            if bad or not vals:
                probs.append(f"{bad or v} not offered for: {f.label}")
        elif f.kind in CHOICE or (f.kind == "combobox" and f.options):
            if not isinstance(v, str) or match_option(f.options, v) is None:
                probs.append(f"'{v}' is not an offered option for: {f.label}")
        elif f.kind in MULTI and f.options:
            vals = _as_list(v)
            bad = [x for x in vals if not isinstance(x, str) or match_option(f.options, x) is None]
            if bad:
                probs.append(f"{bad} not offered for: {f.label}")
        elif f.kind == "yesno":
            # A Yes/No question (Ashby's paired buttons): either answer is valid; "required" only means answered.
            if not (isinstance(v, bool) or (isinstance(v, str) and _n(v) in YES_NO_WORDS)):
                probs.append(f"expected yes/no for: {f.label}")
        elif f.kind in ("boolean", "checkbox"):
            # A single tick box (consent, "I certify"): required means it must be ticked.
            if not isinstance(v, bool):
                probs.append(f"expected true/false for: {f.label}")
            elif f.required and v is not True:
                probs.append(f"required box not ticked: {f.label}")
        elif f.kind == "file":
            if not (isinstance(v, str) and v in FILE_TOKENS):
                probs.append(f"file field must be @cv or @cover: {f.label}")
            elif v == "@cover" and not has_cover:
                probs.append(f"no cover letter PDF exists, cannot upload @cover: {f.label}")
        elif f.kind in TEXT or f.kind == "combobox":
            if not isinstance(v, str):
                probs.append(f"expected text for: {f.label}")
            elif f.max_length and len(v) > f.max_length:
                probs.append(f"answer longer than {f.max_length} chars for: {f.label}")
        else:
            probs.append(f"unsupported field kind '{f.kind}' for: {f.label}")
    return probs + rule_violations(page, answers)


SELF_ID_LABEL = re.compile(r"gender|\brace\b|racial|ethnic|hispanic|orientation|transgender|disabilit|veteran", re.I)


def _only_selected_vanished(before: list, after: list, answered: list) -> bool:
    """The list after filling is the list before minus the options just chosen, and nothing else changed."""
    b, a = {_n(o) for o in before}, {_n(o) for o in after}
    chosen = {_n(x) for x in answered if isinstance(x, str)}
    return bool(chosen) and a < b and (b - a) <= chosen and bool(chosen & b)


def no_surprises(before, after, answers=None) -> list:
    old = {f.key: f for f in before.fields}
    probs = []
    for f in after.fields:
        b = old.get(f.key)
        if b is None:
            probs.append(f"field appeared after filling: {f.label}")
            continue
        if b.kind != f.kind:
            probs.append(f"field kind changed after filling: {f.label}")
        if f.required and not b.required:
            probs.append(f"field became required after filling: {f.label}")
        if b.kind == f.kind == "combobox" and (not b.options or b.searchable or f.searchable):
            continue          # a free typeahead (place search): its suggestions after filling are not new options
        if {_n(o) for o in b.options} != {_n(o) for o in f.options}:
            if answers is None:
                if b.options and f.options:
                    probs.append(f"options changed after filling: {f.label}")
            else:
                vals = [x for x in _as_list(answers.values.get(f.key)) if not _empty(x)]
                if SELF_ID_LABEL.search(f.label or "") and _only_selected_vanished(b.options, f.options, vals):
                    continue          # a multi-select list hides the options already chosen (Greenhouse EEO)
                if vals and any(not isinstance(x, str) or match_option(f.options, x) is None for x in vals):
                    probs.append(f"options changed, answer no longer offered for: {f.label}")
    return probs


def pre_submit(*, company, key, url, evaluation, pages, tracker, caps, deny, markers, today, daily_cap,
               allow_empty_final=False) -> list:
    """allow_empty_final: the adapter's final_page_may_be_empty (a read-only Review step). A field-less page is then
    accepted only as the final page of a multi-page form, and at least one page must still have fields."""
    probs = []
    if deny.is_denied(company):
        probs.append(f"defense deny list: {company}")
    if evaluation.veto != "pass":
        probs.append(f"veto {evaluation.veto}: {evaluation.veto_reason}")
    if not evaluation.eligible:
        probs.append(f"ineligible: {evaluation.ineligible_reason}")
    if not pages:
        probs.append("no form pages validated")
    pages = pages or []
    if pages and not any(pg.fields for pg, _ in pages):
        probs.append("no form page has fields")
    for i, (pg, ans) in enumerate(pages):
        review = allow_empty_final and len(pages) > 1 and i == len(pages) - 1
        if not pg.fields and not review:
            probs.append(f"form page with no fields: page {i}")
        probs.extend(validate_answers(pg, ans))
    ok, why = company_cap_ok(company, tracker, caps, today)
    if not ok:
        probs.append(why)
    ok, why = daily_cap_ok(tracker, today, daily_cap)
    if not ok:
        probs.append(why)
    if key in tracker.keys() or norm_url(url) in tracker.sources():
        probs.append("already in tracker")
    else:
        pid = posting_id(url)
        if pid and pid in tracker.posting_ids():
            probs.append("already applied (same posting)")
    try:
        blocked = markers.blocked(key, url)
    except ValueError:
        probs.append(f"invalid marker key: {key}")
    else:
        if blocked:
            probs.append(blocked)
    return probs
