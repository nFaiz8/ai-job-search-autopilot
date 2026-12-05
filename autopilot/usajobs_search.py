"""USAJobs job source (federal postings): https://data.usajobs.gov/api/search.

The search response carries the full posting text, so scrape() caches it (source cache) and fetch_detail() reads it
back; an uncached id falls back to the public page https://www.usajobs.gov/job/<id>, which needs no key.
The registered email (User-Agent) and the API key come from autopilot/usajobs.json (gitignored), else the Keychain,
and are never logged. Optional source: with neither, scrape() skips it."""
import json
import logging
import re
import socket
import time
import urllib.error
import urllib.request
from pathlib import Path

from autopilot.models import Candidate
from autopilot.sweep import FOREIGN_RE, is_us_location
from autopilot.source_cache import SourceCache
from autopilot.workday_search import html_to_text

log = logging.getLogger(__name__)

SERVICE = "autopilot-usajobs"
URL = "https://data.usajobs.gov/api/search"
PAGE_URL = "https://www.usajobs.gov/job/{id}"
HIRING_PATH = "public;student"
RESULTS_PER_PAGE = 500
MAX_PAGES = 6              # per query
DATE_POSTED = 30           # days
MAX_GRADE = 7              # GS/GP postings starting above this are not entry level
TIMEOUT = 60
POLITE_DELAY = 0.5
RETRIES = 2
MAX_LOCATIONS = 6
DETAIL_CAP = 40000

# OPM series: 0801 general engineering, 0802 engineering technician, 0830 mechanical engineering, 0850 electrical
# engineering, 0854 computer engineering, 0855 electronics engineering, 0856 electronics technician, 0861 aerospace
# engineering.
SERIES = ["0801", "0802", "0830", "0850", "0854", "0855", "0856", "0861"]
KEYWORDS = ["student trainee engineering", "pathways intern engineer", "electrical engineer intern",
            "electronics engineer"]
CONFIG_FILE = Path(__file__).resolve().parent / "usajobs.json"   # {"email": "...", "api_key": "..."}; gitignored

# http: (url, headers) -> parsed JSON
_ID_RE = re.compile(r"usajobs:\d{1,12}")
_UA = "Mozilla/5.0 (compatible; job-search-autopilot/1.0)"


def get_credentials(config_file=None) -> "tuple | None":
    """(api_key, email): usajobs.json first, then the Keychain. None when neither holds both (the key is never logged)."""
    try:
        d = json.loads(Path(config_file or CONFIG_FILE).read_text(encoding="utf-8"))
        key, email = str(d.get("api_key") or "").strip(), str(d.get("email") or "").strip()
        if key and email:
            return key, email
    except FileNotFoundError:
        pass
    except (OSError, ValueError, AttributeError) as e:
        log.warning("usajobs: %s unreadable (%s)", Path(config_file or CONFIG_FILE).name, type(e).__name__)
    try:
        from autopilot import vault
        key, email = vault.get_secret(SERVICE, "api_key"), vault.get_secret(SERVICE, "email")
    except Exception as e:  # noqa: BLE001
        log.warning("usajobs: Keychain unavailable (%s)", type(e).__name__)
        return None
    return (key, email) if key and email else None


def default_http(url: str, headers: dict) -> dict:
    """urllib JSON GET: 60s timeout, 2 retries with backoff on 429/5xx/timeouts, polite delay before each call."""
    for attempt in range(RETRIES + 1):
        time.sleep(POLITE_DELAY)
        try:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            if e.code != 429 and e.code < 500 or attempt == RETRIES:
                raise
        except (urllib.error.URLError, socket.timeout, TimeoutError, ConnectionError):
            if attempt == RETRIES:
                raise
        time.sleep(2 ** attempt)
    raise RuntimeError("unreachable")


def _headers(creds: tuple) -> dict:
    key, email = creds
    return {"Host": "data.usajobs.gov", "User-Agent": email, "Authorization-Key": key,
            "Accept": "application/json"}


def queries() -> list:
    base = {"HiringPath": HIRING_PATH, "DatePosted": DATE_POSTED, "ResultsPerPage": RESULTS_PER_PAGE}
    return [{**base, "JobCategoryCode": ";".join(SERIES)}] + [{**base, "Keyword": k} for k in KEYWORDS]


def _url(params: dict, page: int) -> str:
    from urllib.parse import urlencode
    return f"{URL}?{urlencode({**params, 'Page': page}, safe=';')}"


def _grade_too_high(d: dict) -> bool:
    plans = {str(g.get("Code", "")).upper() for g in (d.get("JobGrade") or []) if isinstance(g, dict)}
    if not plans & {"GS", "GP"}:
        return False
    low = ((d.get("UserArea") or {}).get("Details") or {}).get("LowGrade")
    try:
        return int(str(low).strip()) > MAX_GRADE
    except (TypeError, ValueError):
        return False


def _loc_ok(name: str) -> bool:
    """Federal postings are US jobs: keep a place unless it names somewhere abroad without US evidence."""
    return bool(name) and (is_us_location(name) or not FOREIGN_RE.search(name.lower()))


def _locations(d: dict) -> "str | None":
    """Locations that are not clearly abroad, joined; None when the posting has none worth keeping."""
    names = [str(p.get("LocationName", "")).strip() for p in (d.get("PositionLocation") or []) if isinstance(p, dict)]
    names = [n for n in names if n]
    if not names:
        disp = (d.get("PositionLocationDisplay") or "").strip()
        return disp if _loc_ok(disp) else None
    keep = [n for n in names if _loc_ok(n)]
    return "; ".join(keep[:MAX_LOCATIONS]) if keep else None


def to_candidate(item: dict) -> "Candidate | None":
    d = item.get("MatchedObjectDescriptor") or {}
    oid = str(item.get("MatchedObjectId") or "").strip()
    if not oid.isdigit() or _grade_too_high(d):
        return None
    loc = _locations(d)
    if loc is None:
        return None
    return Candidate(company=d.get("OrganizationName") or d.get("DepartmentName") or "",
                     title=(d.get("PositionTitle") or "").strip(), location=loc,
                     url=d.get("PositionURI") or PAGE_URL.format(id=oid), source="usajobs",
                     source_id=f"usajobs:{oid}", date=(d.get("PublicationStartDate") or "")[:10] or None)


def _pay(d: dict) -> str:
    out = []
    for p in d.get("PositionRemuneration") or []:
        lo, hi, unit = p.get("MinimumRange"), p.get("MaximumRange"), p.get("RateIntervalCode") or ""
        if lo or hi:
            out.append(f"${lo} - ${hi} {unit}".strip())
    return "; ".join(out)


def _listing(v) -> str:
    if isinstance(v, (list, tuple)):
        return "\n".join(f"- {x}" for x in v if x)
    return str(v or "")


def to_text(item: dict) -> str:
    d = item.get("MatchedObjectDescriptor") or {}
    det = (d.get("UserArea") or {}).get("Details") or {}
    grades = "/".join(str(g.get("Code", "")) for g in (d.get("JobGrade") or []) if isinstance(g, dict))
    who = det.get("WhoMayApply")
    who = who.get("Name") if isinstance(who, dict) else who
    head = [d.get("PositionTitle", ""), f"Organization: {d.get('OrganizationName', '')}",
            f"Department: {d.get('DepartmentName', '')}", f"Locations: {d.get('PositionLocationDisplay', '')}",
            f"Grade: {grades} {det.get('LowGrade', '')}-{det.get('HighGrade', '')}".strip(),
            f"Pay: {_pay(d)}", f"Opens: {(d.get('PublicationStartDate') or '')[:10]}",
            f"Closes: {(d.get('ApplicationCloseDate') or '')[:10]}", f"Who may apply: {who or ''}",
            d.get("PositionURI", "")]
    parts = ["\n".join(h for h in head if h.split(": ", 1)[-1].strip(" -"))]
    for label, val in (("Summary", det.get("JobSummary")), ("Major duties", det.get("MajorDuties")),
                       ("Qualification summary", d.get("QualificationSummary")),
                       ("Requirements", det.get("Requirements")), ("Education", det.get("Education")),
                       ("Evaluations", det.get("Evaluations"))):
        text = _listing(val).strip()
        if text:
            parts.append(f"{label}:\n{html_to_text(text)}")
    return "\n\n".join(parts)


def search_all(creds: tuple, http=None, details: "dict | None" = None, plan=None):
    """(candidates, stats): each query pages until SearchResultCountAll or MAX_PAGES; a failing query is logged,
    counted and skipped (an auth error ends the search). Deduped by MatchedObjectId; `details` is filled in place."""
    http = http or default_http
    headers = _headers(creds)
    found: dict = {}
    failed = requests = 0
    stop = False
    for params in (queries() if plan is None else plan):
        got = 0
        for page in range(1, MAX_PAGES + 1):
            requests += 1
            try:
                data = http(_url(params, page), headers)
            except Exception as e:  # noqa: BLE001 - one bad query must never abort the scrape
                failed += 1
                log.warning("usajobs: query %s page %d failed: %s", params.get("Keyword") or "series", page,
                            type(e).__name__)
                stop = isinstance(e, urllib.error.HTTPError) and e.code in (401, 403)
                break
            res = data.get("SearchResult") or {}
            items = [i for i in (res.get("SearchResultItems") or []) if isinstance(i, dict)]
            got += len(items)
            for it in items:
                found.setdefault(str(it.get("MatchedObjectId")), it)
            if not items or got >= int(res.get("SearchResultCountAll") or 0):
                break
        if stop:
            break
    cands = []
    for oid, it in found.items():
        c = to_candidate(it)
        if c is None:
            continue
        cands.append(c)
        if details is not None:
            details[c.source_id] = {"title": c.title, "company": c.company, "location": c.location, "url": c.url,
                                    "text": to_text(it)}
    log.info("usajobs: %d requests, %d postings", requests, len(cands))
    return cands, {"usajobs": len(cands), "usajobs_failed": failed, "usajobs_skipped": 0,
                   "usajobs_requests": requests}


def fetch_detail(source_id: str, cache_path=None, fetch_page=None) -> str:
    if not _ID_RE.fullmatch(source_id or ""):
        raise ValueError(f"not a usajobs source id: {source_id!r}")
    if cache_path is None:
        from autopilot.paths import Settings
        cache_path = Settings.default().source_cache
    e = SourceCache(cache_path).get(source_id)
    if e and e.get("text"):
        return e["text"][:DETAIL_CAP]
    url = PAGE_URL.format(id=source_id.split(":", 1)[1])
    page = (fetch_page or _fetch_page)(url)
    text = html_to_text(page or "")
    if not text:
        raise RuntimeError(f"{source_id}: not cached and {url} had no text")
    return f"{url}\n\n{text}"[:DETAIL_CAP]


def _fetch_page(url: str) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": _UA, "Accept": "text/html"})
    with urllib.request.urlopen(req, timeout=20) as resp:
        return resp.read(2_000_000).decode("utf-8", "replace")
