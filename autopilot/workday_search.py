"""Workday job source: the public CXS JSON API every myworkdayjobs.com career site exposes (no auth).

Optional curated source (autopilot/workday-companies.json, empty by default; AUTOPILOT_WORKDAY=0 turns it off). Unlike
sweep.py, which asks every board only for "intern" and stops at 15 pages, this one queries each configured site with
engineering keywords (big tenants) or lists a small site whole, and reads the full posting text from the CXS API.

(autopilot/adapters/workday.py is the form-filling adapter; this module only searches and reads postings.)
"""
import html
import json
import logging
import re
import socket
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from html.parser import HTMLParser
from pathlib import Path
from typing import Callable
from urllib.parse import urlsplit

from autopilot.models import Candidate

log = logging.getLogger(__name__)

Http = Callable[[str, str, "dict | None"], dict]   # (method, url, json_body | None) -> parsed JSON

PAGE = 20                 # Workday's maximum page size
PER_KEYWORD_CAP = 500
PER_SITE_CAP = 2000
SMALL_SITE_TOTAL = 300    # at or below this an unfiltered listing is cheaper than ~20 keyword queries
MAX_SITES_AT_ONCE = 2   # 2026-11-22: 4 at once drew HTTP 429 from about a dozen big sites
TIMEOUT = 20
POLITE_DELAY = 0.6
RETRIES = 2
RETRIES_429 = 5          # rate limiting is common on big sites: wait it out instead of losing the site
MAX_WAIT_429 = 60

KEYWORDS = [
    "electrical engineer", "hardware engineer", "embedded", "firmware", "power electronics", "analog", "rf engineer",
    "pcb", "fpga", "asic", "test engineer", "validation", "controls engineer", "mechatronics", "systems engineer",
    "intern", "internship", "co-op",
]

_LOCALE = re.compile(r"^[a-z]{2}(?:-[A-Za-z]{2,4})?$")
_UA = "Mozilla/5.0 (compatible; job-search-autopilot/1.0)"


# ---- config -----------------------------------------------------------------------------------
def parse_url(url: str) -> tuple:
    """(host, site) from a career-site URL, allowing an /en-US/ style locale prefix."""
    parts = urlsplit((url or "").strip())
    segs = [s for s in parts.path.split("/") if s]
    if segs and _LOCALE.match(segs[0]) and len(segs) > 1:
        segs = segs[1:]
    if not parts.hostname or not segs:
        raise ValueError(f"not a Workday career-site URL: {url!r}")
    return parts.hostname.lower(), segs[0]


def load_companies(path) -> list:
    """The configured sites with host/tenant/site filled in; a missing file or a bad entry yields nothing for it."""
    p = Path(path)
    if not p.is_file():
        return []
    out = []
    for c in json.loads(p.read_text(encoding="utf-8")):
        try:
            host, site = parse_url(c["url"])
            tenant = c.get("tenant") or host.split(".")[0]
            out.append({**c, "host": host, "tenant": tenant, "site": c.get("site") or site})
        except (KeyError, ValueError, TypeError) as e:
            log.warning("workday: skipping bad config entry %r: %s", c, e)
    return out


def _host(company: dict) -> str:
    return company.get("host") or parse_url(company["url"])[0]


def _base(company: dict) -> str:
    return f"https://{_host(company)}/wday/cxs/{company['tenant']}/{company['site']}"


def public_url(company: dict, external_path: str) -> str:
    return f"https://{_host(company)}/en-US/{company['site']}{external_path}"


# ---- http -------------------------------------------------------------------------------------
def default_http(method: str, url: str, body: "dict | None" = None) -> dict:
    """urllib JSON request: 20s timeout, 2 retries with backoff on 429/5xx/timeouts, polite delay before each call."""
    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {"Accept": "application/json", "User-Agent": _UA}
    if data is not None:
        headers["Content-Type"] = "application/json"
    attempt = 0
    while True:
        time.sleep(POLITE_DELAY)
        wait = 2 ** attempt
        try:
            req = urllib.request.Request(url, data=data, headers=headers, method=method)
            with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            if e.code == 429:
                if attempt >= RETRIES_429:
                    raise
                wait = _retry_after(e, 5 * 2 ** attempt)
            elif e.code < 500 or attempt >= RETRIES:
                raise
        except (urllib.error.URLError, socket.timeout, TimeoutError, ConnectionError):
            if attempt >= RETRIES:
                raise
        attempt += 1
        time.sleep(wait)


def _retry_after(err, default: float) -> float:
    """Seconds to wait after a 429: the server's Retry-After (in seconds) when given, capped at MAX_WAIT_429."""
    try:
        v = float((err.headers or {}).get("Retry-After") or default)
    except (TypeError, ValueError):
        v = default
    return max(1.0, min(v, MAX_WAIT_429))


# ---- search -----------------------------------------------------------------------------------
def _query(company: dict, http: Http, text: str, cap: int, max_pages: "int | None", sink: dict) -> None:
    """Page one search into sink (externalPath -> posting), stopping at the first page's total, an empty page,
    the per-keyword cap or max_pages."""
    offset, total, got, pages = 0, None, 0, 0
    while True:
        data = http("POST", _base(company) + "/jobs",
                    {"appliedFacets": {}, "limit": PAGE, "offset": offset, "searchText": text})
        rows = data.get("jobPostings") or []
        if total is None:
            total = int(data.get("total") or 0)    # later pages may report 0: keep the first page's
        pages += 1
        for r in rows:
            if r.get("externalPath"):
                sink.setdefault(r["externalPath"], r)
        got += len(rows)
        offset += PAGE
        if not rows or offset >= total or got >= cap or len(sink) >= PER_SITE_CAP:
            return
        if max_pages is not None and pages >= max_pages:
            return


def search_site(company: dict, http: Http, keywords=None, max_pages: "int | None" = None,
                small_site_shortcut: bool = True, errors: "list | None" = None) -> list:
    """Postings of one site (deduped by externalPath). Small sites are listed whole; big ones by keyword."""
    keywords = KEYWORDS if keywords is None else keywords
    sink: dict = {}
    first = http("POST", _base(company) + "/jobs",
                 {"appliedFacets": {}, "limit": PAGE, "offset": 0, "searchText": ""})
    total = int(first.get("total") or 0)
    if small_site_shortcut and total <= SMALL_SITE_TOTAL:
        _query(company, http, "", PER_SITE_CAP, max_pages, sink)
        return list(sink.values())
    for kw in keywords:
        if len(sink) >= PER_SITE_CAP:
            break
        try:
            _query(company, http, kw, PER_KEYWORD_CAP, max_pages, sink)
        except Exception as e:  # noqa: BLE001 - keep what the earlier keywords found
            if not sink:
                raise
            log.warning("workday: site %s stopped at keyword %r (%s: %s); keeping %d postings",
                        company.get("name"), kw, type(e).__name__, e, len(sink))
            if errors is not None:
                errors.append(e)
            break
    return list(sink.values())


def search_all(companies: list, http: "Http | None" = None, keywords=None) -> tuple:
    """(candidates, stats) over every site: up to MAX_SITES_AT_ONCE sites at once, a failing site is logged, counted and skipped."""
    http = http or default_http

    def one(c):
        partial: list = []
        try:
            return [to_candidate(c, p) for p in search_site(c, http, keywords, errors=partial)], \
                ("partial" if partial else None)
        except Exception as e:  # noqa: BLE001 - one broken site must never abort the scrape
            log.warning("workday: site %s failed: %s: %s", c.get("name"), type(e).__name__, e)
            return [], "failed"
    if not companies:
        return [], {"workday": 0, "workday_sites_failed": 0, "workday_sites_partial": 0}
    with ThreadPoolExecutor(max_workers=min(MAX_SITES_AT_ONCE, len(companies))) as ex:
        results = list(ex.map(one, companies))
    cands = [c for rows, _ in results for c in rows]
    return cands, {"workday": len(cands), "workday_sites_failed": sum(1 for _, e in results if e == "failed"),
                   "workday_sites_partial": sum(1 for _, e in results if e == "partial")}


# ---- candidates -------------------------------------------------------------------------------
def _posted_date(text: str, today: date) -> str:
    t = (text or "").lower()
    if "today" in t:
        return today.isoformat()
    if "yesterday" in t:
        return (today - timedelta(days=1)).isoformat()
    m = re.search(r"(\d+)\+?\s*days?\s*ago", t)
    return (today - timedelta(days=int(m.group(1)))).isoformat() if m else ""


def to_candidate(company: dict, posting: dict, today: "date | None" = None) -> Candidate:
    path = posting["externalPath"]
    return Candidate(
        company=company["name"], title=posting.get("title", ""), location=posting.get("locationsText", "") or "",
        url=public_url(company, path), source="workday",
        source_id=f"workday:{company['tenant']}:{company['site']}:{path}",
        date=_posted_date(posting.get("postedOn", ""), today or date.today()))


# ---- detail -----------------------------------------------------------------------------------
class _Text(HTMLParser):
    BLOCK = {"p", "div", "br", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "ul", "ol", "table"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out: list = []
        self.skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self.skip += 1
        elif tag == "li":
            self.out.append("\n- ")
        elif tag in self.BLOCK:
            self.out.append("\n")

    def handle_endtag(self, tag):
        if tag in ("script", "style"):
            self.skip = max(0, self.skip - 1)
        elif tag in self.BLOCK and tag != "br":
            self.out.append("\n")

    def handle_data(self, data):
        if not self.skip:
            self.out.append(data)


def html_to_text(src: str) -> str:
    p = _Text()
    p.feed(src or "")
    p.close()
    text = html.unescape("".join(p.out)).replace("\xa0", " ")
    lines = [re.sub(r"[ \t]+", " ", ln).strip() for ln in text.split("\n")]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def fetch_detail(source_id: str, http: "Http | None" = None, companies: "list | None" = None) -> str:
    """Plain-text posting for a workday source_id. `companies` (the config) supplies the host the id omits."""
    kind, tenant, site, path = (source_id.split(":", 3) + ["", "", ""])[:4]
    if kind != "workday" or not path.startswith("/") or ".." in path or "?" in path or "#" in path:
        raise ValueError(f"not a workday source id: {source_id}")
    if companies is None:
        from autopilot.paths import Settings
        companies = load_companies(Settings.default().workday_companies)
    company = next((c for c in companies if c["tenant"] == tenant and c["site"] == site), None)
    if company is None:
        raise RuntimeError(f"workday site {tenant}/{site} is not in the config")
    data = (http or default_http)("GET", _base(company) + path, None)
    info = data.get("jobPostingInfo") or {}
    locs = [info.get("location", "")] + list(info.get("additionalLocations") or [])
    head = [info.get("title", ""), company["name"], "; ".join(x for x in locs if x)]
    for label, key in (("Time type", "timeType"), ("Start date", "startDate"), ("Req ID", "jobReqId")):
        if info.get(key):
            head.append(f"{label}: {info[key]}")
    head.append(info.get("externalUrl") or public_url(company, path))
    return "\n".join(h for h in head if h) + "\n\n" + html_to_text(info.get("jobDescription", ""))
