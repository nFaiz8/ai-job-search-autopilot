"""Daily and per-company submission caps, counted from the tracker (the source of truth)."""
import json
import os
import sys
import tempfile
from datetime import date, timedelta
from pathlib import Path

from autopilot.ledger import norm_company


def _int_not_bool(value, field: str, company: str):
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"company-caps {company!r}: {field} must be an int, got {value!r}")
    return value


# Candidate 2026-12-03: "lets limit all the companies at 10". Counts every application ever sent to the company.
DEFAULT_CAP = (10, None)


def _rules(company: str, caps: dict) -> list:
    """The default limit, plus the company's own when it has one. Both must hold: a stated 10 per 6 months
    does not lift the total of 10."""
    own = caps.get(norm_company(company))
    return [own, DEFAULT_CAP] if own else [DEFAULT_CAP]


def load_caps(path: Path) -> dict:
    raw = json.loads(Path(path).read_text()) if Path(path).exists() else {}
    caps = {}
    for name, rule in raw.items():
        limit = _int_not_bool(rule["max"], "max", name)
        window = rule.get("window_days")
        if window is not None:
            window = _int_not_bool(window, "window_days", name)
        caps[norm_company(name)] = (limit, window)
    return caps


def company_cap_ok(company: str, tracker, caps: dict, today: date, extra: int = 0) -> tuple:
    """extra: submissions (or queued jobs) not yet in the tracker that count toward the cap."""
    dates = tracker.submitted_dates(company)
    for limit, window in _rules(company, caps):
        start = today - timedelta(days=window) if window is not None else None
        used = extra
        for raw in dates:
            if not raw:
                if window is None:
                    used += 1      # sent on an unknown day still counts toward a total
                continue
            try:
                d = date.fromisoformat(raw)
            except ValueError:
                used += 1          # fail closed: an unreadable date still uses up a slot
                continue
            if start is None or d > start:
                used += 1
        label = f"{limit}/{window}d" if window is not None else f"{limit}/ever"
        if used >= limit:
            return False, f"company cap {company} {label} reached ({used} used)"
    return True, ""


def daily_cap_ok(tracker, today: date, cap: int) -> tuple:
    used = tracker.autopilot_count(today.isoformat())
    return (used < cap), (f"daily cap {cap} reached" if used >= cap else "")


# --- Stated limits ---------------------------------------------------------------------------------------------
# A limit the company itself states (posting, career site, rejection email) is recorded here, on top of DEFAULT_CAP
# above; the strictest one stated wins. A hand-entered rule is never loosened or deleted.

def _valid_int(v) -> bool:
    return isinstance(v, int) and not isinstance(v, bool) and v >= 1


def stricter(old: tuple, new: tuple) -> tuple:
    """(max, window_days|None) pairs -> the stricter combination: lower max; longer window, None (ever) longest."""
    (m1, w1), (m2, w2) = old, new
    window = None if (w1 is None or w2 is None) else max(w1, w2)
    return min(m1, m2), window


def record_cap(path: Path, company: str, max_n, window_days, quote: str = "", today: date | None = None,
               log=None) -> tuple | None:
    """Merge a stated limit into company-caps.json (atomic write). Returns the rule now in force as
    (max, window_days), or None when nothing was recorded (bad input, unreadable file): never raises."""
    log = log or (lambda m: print(f"caps: {m}", file=sys.stderr))
    try:
        if not company or not str(company).strip():
            log("no company name; cap not recorded")
            return None
        if not _valid_int(max_n) or not (window_days is None or _valid_int(window_days)):
            log(f"{company}: unusable limit max={max_n!r} window_days={window_days!r}; cap not recorded")
            return None
        path = Path(path)
        raw = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        if not isinstance(raw, dict):
            log(f"{path.name} is not a JSON object; cap not recorded")
            return None
        key = next((k for k in raw if norm_company(k) == norm_company(company)), str(company).strip())
        old = raw.get(key)
        new = (max_n, window_days)
        if old is not None:
            if (not isinstance(old, dict) or not _valid_int(old.get("max"))
                    or not (old.get("window_days") is None or _valid_int(old.get("window_days")))):
                log(f"{key}: existing rule is malformed; cap not recorded")
                return None
            cur = (old["max"], old.get("window_days"))
            merged = stricter(cur, new)
            if merged == cur:
                return cur            # nothing stricter: leave the existing (possibly hand-entered) entry untouched
        else:
            merged = new
        entry = dict(old) if isinstance(old, dict) else {}
        entry.update({"max": merged[0], "window_days": merged[1],
                      "source": str(quote or "")[:300], "found": (today or date.today()).isoformat()})
        raw[key] = entry
        fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=path.name + ".", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(raw, f, indent=2)
                f.write("\n")
            os.replace(tmp, path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
        return merged
    except Exception as e:  # noqa: BLE001 - a cap that cannot be recorded must never crash the run
        log(f"{company}: could not record cap ({type(e).__name__}: {e})")
        return None


def record_found_caps(path: Path, company: str, caps_found, today: date | None = None, log=None) -> dict:
    """Record the company-wide limits an evaluation found. scope "role" (apply once to this position) needs no
    entry: dedupe already stops a second application to the same role; a missing scope means company.
    Returns {"recorded": [(max, window)...], "role": n}."""
    out = {"recorded": [], "role": 0}
    for c in caps_found if isinstance(caps_found, list) else []:
        if not isinstance(c, dict):
            continue
        if c.get("scope") == "role":
            out["role"] += 1
            continue
        got = record_cap(path, company, c.get("max"), c.get("window_days"), c.get("quote", ""), today, log)
        if got:
            out["recorded"].append(got)
    return out
