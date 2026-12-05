"""Decision-email watcher: texts the user when an application decision lands in Gmail.

Read-only. Email content is untrusted data: it is only read and keyword-matched, links are never followed and
nothing in it is acted on. Rules are plain keywords (see classify), no LLM.

    python -m autopilot.decisions [--dry-run] [--since-days N]
"""
import argparse
import csv
import json
import re
import subprocess
import sys
import time
from datetime import datetime
from email.utils import parseaddr
from pathlib import Path

from autopilot.paths import Settings

ATS_DOMAINS = ("greenhouse-mail.io", "greenhouse.io", "lever.co", "hire.lever.co", "ashbyhq.com", "myworkday.com",
               "workday.com", "smartrecruiters.com", "icims.com")
SUFFIXES = {"inc", "incorporated", "llc", "llp", "lp", "ltd", "limited", "corp", "corporation", "co", "company", "plc", "gmbh"}
MAX_TEXTS = 10
OVERLAP_S = 600            # re-scan a little before the last check; processed IDs dedupe
KEEP_IDS = 3000
MAX_LEN = 300

RULES = [   # precedence order: first class with any hit wins
    ("OFFER", ["offer letter", "pleased to offer", "extend an offer"]),
    ("INTERVIEW", ["interview", "schedule a call", "next steps", "phone screen", "availability", "meet with"]),
    ("ASSESSMENT", ["assessment", "coding challenge", "hackerrank", "codesignal", "take-home", "take home"]),
    ("REJECTED", ["unfortunately", "not moving forward", "other candidates", "will not be moving",
                  "decided to pursue", "position has been filled", "regret to inform",
                  "decided not to move forward", "not to move forward", "not be moving forward"]),
]
# Interview keywords that are boilerplate in receipts and rejections ("we will contact candidates we wish to
# interview", "reach out with next steps") only count when phrased as a concrete, unconditional invitation.
STRONG_INTERVIEW = re.compile(
    r"schedule a call|phone screen|meet with|availability|"
    r"(invite|invitation|schedul\w*|arrang\w*|set up|like to|love to|want to|request)\W+(?:\w+\W+){0,4}interview|"
    r"interview\W+(invitation|invite|request|slot|time)")
CONDITIONAL = re.compile(r"\bif\b|should|will be in touch|will reach out|\bmay\b|might|wish to|\bonce\b|\bwhen\b|"
                         r"\bshortlist")
RECEIPT = ["thank you for applying", "thanks for applying", "we have received your application",
           "we've received your application", "application received", "received your application"]
ACCOUNT = re.compile(r"verify your (e-?mail|account)|verification (code|link)|confirm your (e-?mail|account)|"
                     r"activate your account|reset your password|password reset|set (up )?your password|"
                     r"one-time (code|passcode)|security code", re.I)


def norm(name: str) -> str:
    """Lowercase, drop punctuation and trailing Inc/LLC/Corp-style words."""
    words = re.sub(r"[^a-z0-9]+", " ", name.lower()).split()
    while len(words) > 1 and words[-1] in SUFFIXES:
        words.pop()
    return " ".join(words)


def _phrase_in(phrase: str, text: str) -> bool:
    return bool(phrase) and re.search(r"(?<![a-z0-9])" + re.escape(phrase) + r"(?![a-z0-9])", text) is not None


def load_companies(tracker: Path) -> list:
    """[(normalized name, display name, [roles])] for applied/drafted rows."""
    by = {}
    with open(tracker, newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            if row.get("status", "").strip().lower() not in ("applied", "drafted"):
                continue
            n = norm(row.get("company", ""))
            if n:
                by.setdefault(n, (row["company"].strip(), []))[1].append(row.get("role", "").strip())
    return [(n, d, r) for n, (d, r) in by.items()]


def _header(msg: dict, name: str) -> str:
    for h in msg.get("payload", {}).get("headers", []) or []:
        if h.get("name", "").lower() == name:
            return h.get("value", "")
    return ""


def _body(msg: dict) -> str:
    from autopilot.gmail import _texts
    out = []
    for t in _texts(msg.get("payload", {})):
        out.append(re.sub(r"<[^>]+>", " ", t))
    return re.sub(r"\s+", " ", " ".join(out)).strip()


def _is_ats(domain: str) -> bool:
    return any(domain == d or domain.endswith("." + d) for d in ATS_DOMAINS)


def match_company(display: str, domain: str, subject: str, body: str, companies: list):
    """Return (company tuple, how) or None. Sender name/domain match directly; ATS senders need the name in the
    subject or body; other senders may match on the subject, or the body for distinctive (long or multi-word) names."""
    sender_name, subj, text = norm(display), norm(subject), norm(body)
    label = domain.split(".")[-2] if domain.count(".") else domain
    ats = _is_ats(domain)
    best = None
    for c in companies:
        n = c[0]
        squashed = n.replace(" ", "")
        how = None
        if not ats and (_phrase_in(n, sender_name) or (len(squashed) >= 3 and squashed == label)):
            how = "sender"
        elif _phrase_in(n, subj):
            how = "subject"
        elif _phrase_in(n, text) and (ats or " " in n or len(squashed) >= 7):
            how = "body"
        if how and (best is None or len(n) > len(best[0][0])):   # longest name wins (Mill vs Mill Creek)
            best = (c, how)
    return best


def classify(subject: str, body: str):
    """OFFER > INTERVIEW > ASSESSMENT > REJECTED, or None to ignore (receipts, account mail, no keywords)."""
    text = (subject + " " + body).lower()
    if ACCOUNT.search(text):
        return None
    receipt = any(r in text for r in RECEIPT)
    hits = {cls: [k for k in kws if k in text] for cls, kws in RULES}
    if hits["OFFER"]:
        return "OFFER"
    strong = any(not CONDITIONAL.search(text[max(0, m.start() - 100):m.start()])
                 for m in STRONG_INTERVIEW.finditer(text))
    if strong:
        return "INTERVIEW"
    if hits["INTERVIEW"] and not receipt and not hits["REJECTED"]:   # weak wording: not in receipts/rejections
        return "INTERVIEW"
    if hits["ASSESSMENT"]:
        return "ASSESSMENT"
    if hits["REJECTED"]:
        if receipt:
            # Receipts hedge: "whether we move forward ... or choose to advance other candidates" (Scout Motors,
            # 2026-11-17). In a receipt a rejection phrase counts only outside such conditional wording.
            hedge = re.compile(r"whether|\bif\b|\bor\b|should|\bmay\b|might|in the event|either")
            real = any(not hedge.search(text[max(0, i - 120):i])
                       for k in hits["REJECTED"] for i in [m.start() for m in re.finditer(re.escape(k), text)])
            if not real:
                return None
        return "REJECTED"
    return None


def _role_for(company: tuple, subject: str, body: str) -> str:
    roles = [r for r in company[2] if r]
    if not roles:
        return subject
    hay = norm(subject + " " + body[:2000])
    for r in roles:
        if _phrase_in(norm(r), hay):
            return r
    return roles[0] if len(roles) == 1 else subject


def evaluate(msg: dict, companies: list):
    """-> dict(company, role, cls, subject, id) or None."""
    subject = re.sub(r"\s+", " ", _header(msg, "subject")).strip()
    display, addr = parseaddr(_header(msg, "from"))
    domain = addr.lower().rpartition("@")[2]
    body = _body(msg)
    m = match_company(display, domain, subject, body, companies)
    if not m:
        return None
    cls = classify(subject, body)
    if cls is None:
        return None
    company = m[0]
    out = {"company": company[1], "role": _role_for(company, subject, body), "cls": cls, "subject": subject,
           "id": msg.get("id", "")}
    if cls == "REJECTED":
        limit = limit_from_rejection(subject, body)
        if limit:
            out["limit"] = limit
    return out


_NUMS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10}
_N = r"(\d{1,3}|" + "|".join(_NUMS) + r")"
# Clear phrases only: a rejection that blames the NUMBER of applications, not the candidate.
TOO_MANY = re.compile(r"too many (job )?applications|(exceed\w*|reach\w*|hit)\W+(?:\w+\W+){0,3}"
                      r"(maximum|max|limit)\W+(?:\w+\W+){0,3}applications|"
                      r"(application|applications) limit|limit (on|of) (the number of )?(job )?applications|"
                      r"applied to (more|too many)\W+(?:\w+\W+){0,3}(positions|roles|jobs)")
CAP_STATED = re.compile(
    r"(?:no more than|maximum of|max of|up to|limit of|limited to|only|at most)\W+" + _N +
    r"\W+(?:\w+\W+){0,2}?applications?\W+(?:\w+\W+){0,2}?(?:in|within|per|during|every|over)\W+"
    r"(?:(?:a|an|any|the|each|one)\W+)?(?:(?:rolling|last|past)\W+)?(?:" + _N + r"\W+)?(day|week|month|year)s?\b")


def limit_from_rejection(subject: str, body: str):
    """-> None, or {"max": n|None, "window_days": n|None, "quote": str} when a rejection blames the number of
    applications. max/window_days are set only when the email states them outright."""
    text = re.sub(r"\s+", " ", subject + " " + body)
    low = text.lower()
    m = TOO_MANY.search(low)
    c = CAP_STATED.search(low)
    if not m and not c:
        return None
    out = {"max": None, "window_days": None, "quote": text[(c or m).start():(c or m).end() + 40][:200]}
    if c:
        n = c.group(1)
        out["max"] = int(n) if n.isdigit() else _NUMS[n]
        per = c.group(2)
        k = 1 if per is None else (int(per) if per.isdigit() else _NUMS[per])
        out["window_days"] = k * {"day": 1, "week": 7, "month": 30, "year": 365}[c.group(3)]
    return out


def format_text(d: dict) -> str:
    subj = d["subject"]
    head = f"JOB UPDATE: {d['company']} - {d['role']} : {d['cls']}. "
    if d.get("limit"):
        head += "(rejected for too many applications) "
    msg = head + f'"{subj}"'
    if len(msg) > MAX_LEN:
        room = MAX_LEN - len(head) - 4
        msg = head + '"' + subj[:max(room, 0)] + '…"'
    return msg[:MAX_LEN]


def send_text(msg: str, script: Path) -> bool:
    try:
        return subprocess.run([str(script), msg], capture_output=True, timeout=90).returncode == 0
    except Exception:  # noqa: BLE001
        return False


def _load(path: Path) -> dict:
    try:
        s = json.loads(path.read_text())
        return s if isinstance(s, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def _save(path: Path, state: dict) -> None:
    state["processed"] = state.get("processed", [])[-KEEP_IDS:]
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=1))
    tmp.replace(path)


def _note_limit(settings, d: dict, now: float, out=print) -> None:
    """A rejection caused by the number of applications: say so, and record the cap when the email states it."""
    lim = d.get("limit")
    if not lim:
        return
    out(f"decisions: {d['company']} rejected for too many applications: \"{lim['quote']}\"")
    with open(settings.logs / "decisions.log", "a") as f:
        f.write(f"\t(application limit: {d['company']} {lim['max']}/{lim['window_days']}d) {lim['quote']}\n")
    if lim["max"]:
        from autopilot.caps import record_cap
        record_cap(settings.caps_file, d["company"], lim["max"], lim["window_days"], lim["quote"],
                   datetime.fromtimestamp(now).date())


def _log(path: Path, d: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    clean = lambda s: str(s).replace("\t", " ").replace("\n", " ")  # noqa: E731
    with open(path, "a") as f:
        f.write("\t".join([datetime.now().isoformat(timespec="seconds"), clean(d["company"]), d["cls"],
                           clean(d["subject"]), d["id"]]) + "\n")


def fetch_messages(svc, since_epoch: int):
    q = f"after:{int(since_epoch)} -category:promotions -category:social -in:spam -in:trash -in:sent"
    refs, token = [], None
    while True:
        r = svc.users().messages().list(userId="me", q=q, pageToken=token, maxResults=100).execute()
        refs += r.get("messages", []) or []
        token = r.get("nextPageToken")
        if not token or len(refs) >= 500:
            break
    for ref in refs:
        try:
            yield svc.users().messages().get(userId="me", id=ref["id"], format="full").execute()
        except Exception:  # noqa: BLE001 - one bad message must not hide the rest
            continue


def run(settings: Settings, dry_run=False, since_days=None, service=None, send=None, now=None, out=print) -> int:
    now = now or time.time()
    script = settings.autopilot / "text_me.sh"
    send = send or (lambda m: send_text(m, script))
    state_path = settings.autopilot / "decisions_state.json"
    state = _load(state_path)
    today = datetime.fromtimestamp(now).strftime("%Y-%m-%d")

    svc = service or _service()
    if svc is None:
        print("decisions: Gmail unavailable (no usable token); skipping", file=sys.stderr)
        if not dry_run and state.get("reauth_text_date") != today:
            if send("Gmail token needs re-auth"):
                state["reauth_text_date"] = today
                _save(state_path, state)
        return 0

    if since_days is not None or "last_check" not in state:
        since = now - (since_days if since_days is not None else 2) * 86400
    else:
        since = state["last_check"] - OVERLAP_S
    done = set(state.get("processed", []))
    companies = load_companies(settings.tracker)

    found = []
    for msg in fetch_messages(svc, since):
        if msg.get("id") in done:
            continue
        d = evaluate(msg, companies)
        if d:
            found.append(d)

    complete = True
    for d in found[:MAX_TEXTS]:
        text = format_text(d)
        if dry_run:
            out(f"[dry-run] {text}   (gmail id {d['id']})")
            continue
        if send(text):
            done.add(d["id"])
            _log(settings.logs / "decisions.log", d)
            _note_limit(settings, d, now, out)
        else:
            complete = False
            print(f"decisions: text failed for {d['id']}; will retry next run", file=sys.stderr)
    rest = found[MAX_TEXTS:]
    if rest:
        summary = f"JOB UPDATE: {len(rest)} more decision emails: " + "; ".join(f"{d['company']} {d['cls']}" for d in rest)
        summary = summary[:MAX_LEN]
        if dry_run:
            out(f"[dry-run] {summary}")
        elif send(summary):
            for d in rest:
                done.add(d["id"])
                _log(settings.logs / "decisions.log", d)
                _note_limit(settings, d, now, out)
        else:
            complete = False
    if not found:
        out("decisions: no new decision emails")
    if not dry_run:
        if complete:
            state["last_check"] = now
        old = state.get("processed", [])
        state["processed"] = old + [i for i in done if i not in set(old)]
        state.setdefault("last_check", now - 2 * 86400)
        _save(state_path, state)
    return 0


def _service():
    from autopilot.gmail import _service as svc
    return svc()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Text me when an application decision email arrives.")
    ap.add_argument("--dry-run", action="store_true", help="print instead of texting; write no state")
    ap.add_argument("--since-days", type=float, default=None, help="look back N days (default: since last check, first run 2)")
    a = ap.parse_args(argv)
    return run(Settings.default(), dry_run=a.dry_run, since_days=a.since_days)


if __name__ == "__main__":
    sys.exit(main())
