"""Search-only mode ledger: the jobs a run found worth a look (autopilot/found.json),
and the per-day run stats (autopilot/runs/<date>/stats.json). Nothing here drafts or submits anything."""
import json
import os
import re
from collections import Counter
from pathlib import Path

TOP_REASONS = 6


def load(path) -> dict:
    """key -> record. A missing or unreadable file is an empty ledger."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def save(path, data: dict) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=1, sort_keys=True), encoding="utf-8")
    os.replace(tmp, path)


def record(key: str, cand, ev, day: str) -> dict:
    return {"key": key, "company": cand.company, "role": cand.title,
            "location": ev.location or cand.location or "", "salary": ev.salary, "work_mode": ev.work_mode,
            "requirements": list(ev.requirements), "fit": int(ev.score), "why": ev.summary, "url": cand.url,
            "deadline": ev.deadline or "", "sector": ev.sector, "role_type": ev.role_type, "source": cand.source,
            "found": day, "decision": None}


# Filter-out reasons are free text from the evaluator, so nearly every one is unique. They are counted by category
# (first match wins, so the order matters: "requires a California CLS license and 2 years" is a license reason).
REASON_CATEGORIES = [
    ("Unpaid or credit-only", r"unpaid|volunteer|for credit|academic credit|no compensation|stipend only"),
    ("Weapons or defense work", r"weapon|defen[cs]e|missile|munition|lethal|military contractor|deny list"),
    ("Clearance or citizenship rule", r"clearance|itar|export control|citizenship|sponsor"),
    ("Requires MS/PhD", r"\bph ?d\b|doctora|master|\bm ?s\b|\bmsc\b|graduate degree|advanced degree|postdoc"),
    ("Not open to community-college transfer students", r"community college|transfer|four.year|4.year|"
                                                         r"enrolled at|specific universit"),
    ("Language requirement", r"bilingual|fluen|language gate|speak (?:spanish|mandarin|french|german)"),
    ("Too much experience required", r"(?:\d+|one|two|three|four|five|six|seven|eight|nine|ten)\s*\+?\s*"
                                     r"(?:or more |to \d+ |\d+ )?(?:years?|yrs)"),
    ("Location", r"locat|relocat|outside (?:the )?(?:us\b|united)|on.?site in|commut|country|abroad|"
                 r"international|canada|\buk\b|europe|not remote|in person"),
    ("Degree timing (graduation date)", r"degree (?:must be|completed|conferred)|graduat|bachelor s required|"
                                       r"completed (?:a )?degree|start date|before may|"
                                       r"currently enrolled|student status|rising (?:junior|senior)|class of"),
    ("Too much experience required", r"experience|senior|seniority|level ii|\bii\b|\biii\b"),
    ("Not a target role", r"not a (?:target|hardware|engineering)|sales|software|nurs|unrelated|outside field|"
                          r"data science|machine learning|non.engineering"),
]
_CATEGORY_RES = [(label, re.compile(rx)) for label, rx in REASON_CATEGORIES]
_LABELS = {label for label, _ in REASON_CATEGORIES} | {"Other"}


def short_reason(text: str) -> str:
    """'veto: X' / 'ineligible: X' -> one of the REASON_CATEGORIES labels ('Other' when none fits).
    A string that already is a label (an older stats file merged in) stays as it is."""
    raw = str(text or "").strip()
    if raw in _LABELS:
        return raw
    t = re.sub(r"^(veto|ineligible):\s*", "", raw, flags=re.I)
    t = " ".join(re.sub(r"[^a-z0-9+ ]+", " ", t.lower()).split())
    for label, rx in _CATEGORY_RES:
        if rx.search(t):
            return label
    return "Other"


def bucket(fit: int) -> str:
    return "strong" if fit >= 75 else "medium" if fit >= 60 else "weak"


def stats_path(settings, day: str) -> Path:
    return Path(settings.runs) / day / "stats.json"


def write_stats(settings, day: str, run: dict, reasons: Counter) -> dict:
    """Merge this run into the day's stats.json (see the per-field rules below for a second run the same day)."""
    path = stats_path(settings, day)
    try:
        prev = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        prev = {}
    prev = prev if isinstance(prev, dict) else {}
    out = {"date": day}

    def _int(v):
        try:
            return int(v)
        except (TypeError, ValueError):
            return 0
    # Same-day reruns: per-job tallies add up (each job is scored once); scanned/new describe the boards, so a rerun
    # seeing the same boards keeps the larger figure; deferred/errors are the latest run's (errors are retried).
    for k in ("evaluated", "vetoed", "ineligible", "below_threshold"):
        out[k] = _int(prev.get(k, 0)) + _int(run.get(k, 0))
    for k in ("scanned", "new"):
        out[k] = max(_int(prev.get(k, 0)), _int(run.get(k, 0)))
    for k in ("deferred", "errors"):
        out[k] = _int(run.get(k, 0))
    total = Counter()
    for r in prev.get("top_reasons_filtered") or []:
        if isinstance(r, dict) and r.get("reason"):
            try:
                total[short_reason(r["reason"])] += int(r.get("count", 0))   # older files hold raw text
            except (TypeError, ValueError):
                pass
    total.update(reasons)
    buckets = {"strong": 0, "medium": 0, "weak": 0}
    for rec in load(settings.found).values():
        if isinstance(rec, dict) and rec.get("found") == day:
            try:
                buckets[bucket(int(rec.get("fit", 0)))] += 1
            except (TypeError, ValueError):
                pass
    out["fit_buckets"] = buckets
    out["found"] = sum(buckets.values())   # every job matched today, including runs stopped before writing stats
    out["top_reasons_filtered"] = [{"reason": r, "count": n} for r, n in total.most_common(TOP_REASONS)]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(out, indent=1), encoding="utf-8")
    return out
