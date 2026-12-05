"""Classify a URL by ATS. Host matching is exact-apex or dot-suffix; anything odd is "other"."""
import re
from urllib.parse import parse_qs, unquote, urlsplit

_APEX = {
    "greenhouse.io": "greenhouse",
    "lever.co": "lever",
    "ashbyhq.com": "ashby",
    "smartrecruiters.com": "smartrecruiters",
    "myworkdayjobs.com": "workday",
    "myworkdaysite.com": "workday",
}


def _host(url: str) -> str | None:
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    if parts.scheme != "https" or parts.username or parts.password or not parts.hostname:
        return None
    return parts.hostname.lower()


def detect_ats(url: str) -> str:
    host = _host(url or "")
    if not host:
        return "other"
    for apex, name in _APEX.items():
        if host == apex or host.endswith("." + apex):
            return name
    return "other"


def workday_tenant(url: str) -> str | None:
    if detect_ats(url) != "workday":
        return None
    parts = urlsplit(url)
    host = parts.hostname.lower()
    if host.endswith(".myworkdayjobs.com"):
        return host.split(".")[0]
    segs = [s for s in parts.path.split("/") if s]
    if len(segs) >= 2 and segs[0] == "recruiting":
        return segs[1].lower()
    return None


# ---- canonical posting identity ---------------------------------------------------------------
# One posting reached through two URL forms (job-boards. vs boards., /apply, ?lever-source=, a Workday locale segment)
# must map to ONE id, so dedupe and exactly-once never depend on titles or URL spelling.
_SAFE = re.compile(r"^[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+)*$")
_UUID = re.compile(r"^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$", re.I)
_DIGITS = re.compile(r"^\d+$")
_LOCALE = re.compile(r"^[a-z]{2}(?:-[A-Za-z]{2,4})?$")
_SR_ID = re.compile(r"^(\d+)(?:-.*)?$")


def _pid(ats: str, board: str | None, job: str | None) -> str | None:
    if not board or not job:
        return None
    board, job = board.lower(), job.lower()
    if not _SAFE.match(board) or not re.fullmatch(r"[A-Za-z0-9_-]+", job):
        return None
    return f"{ats}.{board}.{job}"


def _greenhouse(parts, segs) -> str | None:
    q = parse_qs(parts.query)
    first = lambda k: (q.get(k) or [None])[0]
    if segs[:2] == ["embed", "job_app"]:
        board, job = first("for"), first("token")
    elif len(segs) >= 3 and segs[1] == "jobs":
        board, job = segs[0], segs[2]
    elif first("gh_jid"):
        board, job = first("for") or (segs[0] if segs else None), first("gh_jid")
    else:
        return None
    return _pid("greenhouse", board, job) if job and _DIGITS.match(job) else None


def _uuid_board(ats: str, segs: list, tails: set) -> str | None:
    if len(segs) < 2 or not _UUID.match(segs[1]) or any(s not in tails for s in segs[2:]):
        return None
    return _pid(ats, segs[0], segs[1])


def _workday(parts, segs) -> str | None:
    host = parts.hostname.lower()
    if segs and _LOCALE.match(segs[0]):
        segs = segs[1:]
    if host.endswith(".myworkdayjobs.com"):
        tenant = host.split(".")[0]
    elif len(segs) >= 2 and segs[0] == "recruiting":
        tenant, segs = segs[1], segs[2:]
    else:
        return None
    if "apply" in segs:
        segs = segs[:segs.index("apply")]
    at = next((i for i, s in enumerate(segs) if s in ("job", "details")), None)
    if at is None or at + 1 >= len(segs):
        return None
    last = segs[-1]
    req = last.rsplit("_", 1)[1] if "_" in last else last
    return _pid("workday", tenant, req)


def _smartrecruiters(segs) -> str | None:
    if len(segs) < 2 or segs[0].lower() == "oneclick-ui":
        return None
    m = _SR_ID.match(segs[1])
    return _pid("smartrecruiters", segs[0], m.group(1)) if m else None


def greenhouse_job(url) -> str | None:
    """'ghjob.<id>' for any URL naming a Greenhouse job: a board URL, or a company page carrying ?gh_jid=. Greenhouse
    job ids are global, so the same posting on a company site and on its board shares this key."""
    if not isinstance(url, str):
        return None
    pid = posting_id(url)
    if pid and pid.startswith("greenhouse."):
        return "ghjob." + pid.rsplit(".", 1)[1]
    try:
        job = (parse_qs(urlsplit(url.strip()).query).get("gh_jid") or [None])[0]
    except ValueError:
        return None
    return f"ghjob.{job}" if job and _DIGITS.match(job) else None


def posting_keys(url) -> set:
    """Every identity of a posting URL: its posting_id and its Greenhouse job key (either may be absent)."""
    return {k for k in (posting_id(url) if isinstance(url, str) else None, greenhouse_job(url)) if k}


def posting_id(url) -> str | None:
    """'<ats>.<board or tenant>.<job id>' (marker-safe: [A-Za-z0-9._-] only), or None for anything unrecognized."""
    ats = detect_ats(url) if isinstance(url, str) else "other"
    if ats == "other":
        return None
    try:
        parts = urlsplit(url.strip())
    except ValueError:
        return None
    raw = [s for s in parts.path.split("/") if s]
    if any(unquote(s) != s for s in raw):          # percent-encoded segments are never trusted as ids
        return None
    if ats == "greenhouse":
        return _greenhouse(parts, raw)
    if ats == "lever":
        return _uuid_board("lever", raw, {"apply", "thanks"})
    if ats == "ashby":
        return _uuid_board("ashby", raw, {"application"})
    if ats == "workday":
        return _workday(parts, raw)
    if ats == "smartrecruiters":
        return _smartrecruiters(raw)
    return None
