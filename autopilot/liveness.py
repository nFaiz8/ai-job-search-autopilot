"""Is a posting still open? Asked of the ATS's public API before a job costs an evaluation, a draft or a Chrome session.

Returns "open", "closed" or "unknown". Only a definite answer counts as closed (a 404/410 from the API, or the
portal's own closed-posting wording); timeouts, 403s, 429s and anything unparsed are "unknown" and the job proceeds.
Idea from career-ops (MIT, liveness-api.mjs / liveness-core.mjs); rewritten here.
"""
import json
import re
import urllib.error
import urllib.request
from urllib.parse import urlsplit

from autopilot.ats import detect_ats, posting_id

UA = "ai-job-search-autopilot"
TIMEOUT = 10
CLOSED_WORDS = re.compile(
    r"no longer (?:available|accepting|open)|position (?:has been )?(?:filled|closed)|job (?:is )?(?:closed|expired)"
    r"|this job (?:posting )?(?:has )?expired|may have closed|is no longer posted|not accepting applications", re.I)
_LOCALE = re.compile(r"^[a-z]{2}(?:-[A-Za-z]{2,4})?$")

Fetch = "callable(url, method, body) -> (status, text)"


def _http(url: str, method: str = "GET", body: bytes | None = None) -> tuple:
    req = urllib.request.Request(url, data=body, method=method,
                                 headers={"User-Agent": UA, "Accept": "application/json, text/html;q=0.8",
                                          **({"Content-Type": "application/json"} if body else {})})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            return r.status, r.read(400_000).decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, ""
    except Exception:  # noqa: BLE001 - network trouble is "unknown", never "closed"
        return 0, ""


def _by_status(status: int) -> str:
    if status in (404, 410):
        return "closed"
    return "open" if status == 200 else "unknown"


def _workday_api(url: str) -> str | None:
    """https://T.wdN.myworkdayjobs.com/[locale/]SITE/job/.../NAME_REQ[/apply] -> the cxs job endpoint."""
    p = urlsplit(url)
    host = (p.hostname or "").lower()
    if not host.endswith(".myworkdayjobs.com"):
        return None
    segs = [s for s in p.path.split("/") if s]
    if segs and _LOCALE.match(segs[0]):
        segs = segs[1:]
    if "apply" in segs:                    # a /apply link can 404 while the posting is live (career-ops note)
        segs = segs[:segs.index("apply")]
    if len(segs) < 3 or segs[1] != "job":
        return None
    return f"https://{host}/wday/cxs/{host.split('.')[0]}/{segs[0]}/{'/'.join(segs[1:])}"


def check(url: str, fetch=_http) -> str:
    ats, pid = detect_ats(url or ""), posting_id(url or "")
    try:
        host = (urlsplit(url).hostname or "").lower()
        if ats == "greenhouse" and pid and host.endswith("greenhouse.io"):   # company pages may name another board
            _, board, job = pid.split(".", 2)
            return _by_status(fetch(f"https://boards-api.greenhouse.io/v1/boards/{board}/jobs/{job}", "GET", None)[0])
        if ats == "lever" and pid:
            _, board, job = pid.split(".", 2)
            host = "api.eu.lever.co" if ".eu." in (urlsplit(url).hostname or "") else "api.lever.co"
            return _by_status(fetch(f"https://{host}/v0/postings/{board}/{job}", "GET", None)[0])
        if ats == "ashby" and pid:
            _, board, job = pid.split(".", 2)
            status, text = fetch(f"https://api.ashbyhq.com/posting-api/job-board/{board}", "GET", None)
            if status != 200:
                return _by_status(status)
            jobs = json.loads(text).get("jobs", [])
            return "open" if any(str(j.get("id", "")).lower() == job for j in jobs) else "closed"
        if ats == "workday":
            api = _workday_api(url)
            if not api:
                return "unknown"
            status, text = fetch(api, "GET", None)
            if status == 200:
                return "open" if '"jobPostingInfo"' in text else "unknown"
            return _by_status(status)
        status, text = fetch(url, "GET", None)        # any other portal: its own page, wording only
        if status in (404, 410):
            return "closed"
        return "closed" if status == 200 and CLOSED_WORDS.search(text) else "unknown"
    except (ValueError, KeyError, AttributeError):
        return "unknown"
