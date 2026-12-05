"""Third job source: sweep EVERY public board on Greenhouse, Lever, Ashby and Workday for intern/co-op postings.

The curated ats-boards CLI knows ~125 boards; this walks the full company directories kept by the MIT-licensed
job-board-aggregator dataset (https://github.com/Riley-Dorrington/job-board-aggregator, formerly Feashliaa/...).
Ported from career-ops scan-ats-full.mjs / dead-boards.mjs (MIT, https://github.com/santifer/career-ops): the source
table, the Workday junk-tenant rule, the 24 h company-list cache and the "only a 404 means dead" board memory.

Read-only public APIs only. `sweep()` never raises for network trouble: it returns whatever it collected.
"""
import json
import re
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

DATASET_BASE = "https://raw.githubusercontent.com/Riley-Dorrington/job-board-aggregator/main/data"
USER_AGENT = "ai-job-search-autopilot"
LIST_TTL_S = 24 * 3600
DEAD_TTL_S = 7 * 24 * 3600
TIMEOUT_S = 10
RETRIES = 2                  # 5xx
BACKOFF_S = 1.5
RETRIES_429 = 5              # rate limiting is common on big Workday tenants: wait it out instead of losing the board
MAX_WAIT_429 = 60            # cap on one wait, whether from Retry-After or from backoff
DEFAULT_BUDGET_S = 20 * 60
SINGLE_HOST_WORKERS = 6      # Greenhouse + Lever + Ashby together: three API hosts, polite
WORKDAY_WORKERS = 20         # one host per tenant (_host_lock keeps it to one worker per host)
WORKDAY_PAGE = 20
WORKDAY_MAX_PAGES = 15

SLUG_RE = re.compile(r"^[A-Za-z0-9._-]+$")
# ~47% of upstream workday rows hold an instance name (wd1, wd5, ...) as the tenant; every such host is unresolvable.
WORKDAY_JUNK_TENANT_RE = re.compile(r"^wd\d+$", re.I)
INTERN_RE = re.compile(r"(?<![a-z])(?:interns?|internships?|co-?ops?|coop)(?![a-z])", re.I)

# (status, parsed JSON or None). status 0 = transport failure (unknown, never "dead").
# On a 429 the data slot may carry {"retry_after": seconds} (the Retry-After header, when numeric).
Http = Callable[..., tuple]


def urllib_http(method: str, url: str, body: dict | None = None, timeout: int = TIMEOUT_S) -> tuple:
    data = json.dumps(body).encode() if body is not None else None
    headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read()
            status = r.status
    except urllib.error.HTTPError as e:
        if e.code == 429:
            try:
                return 429, {"retry_after": float((e.headers or {}).get("Retry-After"))}
            except (TypeError, ValueError):
                pass
        return e.code, None
    except Exception:  # noqa: BLE001 - DNS, timeout, reset: unknown, not dead
        return 0, None
    try:
        return status, json.loads(raw)
    except ValueError:
        return status, None


def _wait_429(data, attempt: int) -> float:
    """Seconds to wait after a 429: Retry-After when given, else exponential backoff; always 1..MAX_WAIT_429."""
    ra = data.get("retry_after") if isinstance(data, dict) else None
    try:
        v = float(ra) if ra is not None else BACKOFF_S * (2 ** attempt)
    except (TypeError, ValueError):
        v = BACKOFF_S * (2 ** attempt)
    return max(1.0, min(v, MAX_WAIT_429))


def _request(http: Http, sleep: Callable, method: str, url: str, body: dict | None = None,
             remaining: Callable | None = None) -> tuple:
    """Retry 429 (up to RETRIES_429, honoring Retry-After) and 5xx (up to RETRIES) with backoff; everything else is
    returned as is. remaining() = seconds left in the sweep budget: a wait never runs past it (the last status is
    returned instead)."""
    r429 = r5xx = 0
    while True:
        status, data = http(method, url, body)
        if status == 429:
            if r429 >= RETRIES_429:
                return status, data
            wait, r429 = _wait_429(data, r429), r429 + 1
        elif 500 <= status:
            if r5xx >= RETRIES:
                return status, data
            wait, r5xx = BACKOFF_S * (2 ** r5xx), r5xx + 1
        else:
            return status, data
        if remaining is not None and wait >= remaining():
            return status, data
        sleep(wait)


# ---- company lists (24 h cache) ---------------------------------------------------------------------------------
def load_list(name: str, cache_dir: Path, http: Http, now: Callable = time.time) -> list:
    cache_dir.mkdir(parents=True, exist_ok=True)
    f = cache_dir / f"sweep-{name}.json"
    try:
        if now() - f.stat().st_mtime < LIST_TTL_S:
            data = json.loads(f.read_text(encoding="utf-8"))
            if isinstance(data, list):
                return data
    except (OSError, ValueError):
        pass
    status, data = http("GET", f"{DATASET_BASE}/{name}_companies.json", None)
    if status == 200 and isinstance(data, list):
        tmp = f.with_suffix(".tmp")
        tmp.write_text(json.dumps(data), encoding="utf-8")
        tmp.replace(f)
        return data
    try:   # stale cache beats nothing
        data = json.loads(f.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except (OSError, ValueError):
        return []


def workday_entries(lines: list) -> list:
    """'tenant|wdN|site' triples, minus junk tenants and anything outside the safe slug charset."""
    out = []
    for line in lines:
        parts = str(line).split("|")
        if len(parts) != 3 or not all(p and SLUG_RE.match(p) for p in parts):
            continue
        if WORKDAY_JUNK_TENANT_RE.match(parts[0]):
            continue
        out.append(tuple(parts))
    return out


# ---- dead boards (only a real 404 counts) ----------------------------------------------------------------------
class DeadBoards:
    def __init__(self, path: Path, now: Callable = time.time):
        self.path, self.now = path, now
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            self.rows = {k: float(v) for k, v in raw.items()} if isinstance(raw, dict) else {}
        except (OSError, ValueError, TypeError):
            self.rows = {}

    def skip(self, key: str) -> bool:
        return self.now() - self.rows.get(key, 0) < DEAD_TTL_S

    def record(self, key: str, status: int) -> None:
        if status == 404:
            self.rows[key] = self.now()
        elif status == 200:
            self.rows.pop(key, None)

    def save(self) -> None:
        horizon = self.now() - DEAD_TTL_S
        live = {k: v for k, v in self.rows.items() if v > horizon}
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(live, sort_keys=True), encoding="utf-8")
            tmp.replace(self.path)
        except OSError:
            pass


# ---- per-ATS parsers: payload -> intern rows ---------------------------------------------------------------------
def _row(company, title, location, url, source_id, date):
    return {"company": company, "title": title, "location": location or "", "url": url, "source": "sweep",
            "source_id": source_id, "date": date}


def _day(value) -> str | None:
    if isinstance(value, (int, float)) and value > 0:     # Lever: epoch milliseconds
        return datetime.fromtimestamp(value / 1000, timezone.utc).date().isoformat()
    if isinstance(value, str) and re.match(r"\d{4}-\d{2}-\d{2}", value):
        return value[:10]
    return None


def parse_greenhouse(slug: str, data) -> list:
    out = []
    for j in (data or {}).get("jobs", []) if isinstance(data, dict) else []:
        title = str(j.get("title") or "")
        if not INTERN_RE.search(title) or not j.get("id"):
            continue
        loc = (j.get("location") or {}).get("name", "") if isinstance(j.get("location"), dict) else ""
        out.append(_row(j.get("company_name") or slug, title, loc,
                        f"https://job-boards.greenhouse.io/{slug}/jobs/{j['id']}",
                        f"greenhouse:{slug}:{j['id']}", _day(j.get("updated_at") or j.get("first_published"))))
    return out


def parse_lever(slug: str, data) -> list:
    out = []
    for j in data if isinstance(data, list) else []:
        title = str(j.get("text") or "")
        if not INTERN_RE.search(title) or not j.get("id"):
            continue
        cats = j.get("categories") or {}
        loc = cats.get("location") or ", ".join(cats.get("allLocations") or [])
        out.append(_row(slug, title, loc, f"https://jobs.lever.co/{slug}/{j['id']}",
                        f"lever:{slug}:{j['id']}", _day(j.get("createdAt"))))
    return out


def parse_ashby(slug: str, data) -> list:
    out = []
    for j in (data or {}).get("jobs", []) if isinstance(data, dict) else []:
        title = str(j.get("title") or "")
        if not INTERN_RE.search(title) or not j.get("id") or j.get("isListed") is False:
            continue
        out.append(_row(slug, title, j.get("location") or "", f"https://jobs.ashbyhq.com/{slug}/{j['id']}",
                        f"ashby:{slug}:{j['id']}", _day(j.get("publishedAt"))))
    return out


def parse_workday(tenant: str, wd: str, site: str, data) -> list:
    out = []
    for j in (data or {}).get("jobPostings", []) if isinstance(data, dict) else []:
        title, path = str(j.get("title") or ""), str(j.get("externalPath") or "")
        if not INTERN_RE.search(title) or not path.startswith("/job/"):
            continue
        out.append(_row(tenant, title, j.get("locationsText") or "",
                        f"https://{tenant}.{wd}.myworkdayjobs.com/{site}{path}",
                        f"workday:{tenant}:{path.rsplit('_', 1)[-1].rsplit('/', 1)[-1]}", None))
    return out


def _fetch_simple(ats: str, slug: str, http: Http, sleep: Callable, remaining: Callable | None = None) -> tuple:
    url, parse = {
        "greenhouse": (f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs", parse_greenhouse),
        "lever": (f"https://api.lever.co/v0/postings/{slug}?mode=json", parse_lever),
        "ashby": (f"https://api.ashbyhq.com/posting-api/job-board/{slug}", parse_ashby),
    }[ats]
    status, data = _request(http, sleep, "GET", url, None, remaining)
    return status, (parse(slug, data) if status == 200 else [])


_HOST_LOCKS: dict = {}
_HOST_LOCKS_GUARD = threading.Lock()


def _host_lock(host: str) -> threading.Lock:
    with _HOST_LOCKS_GUARD:
        return _HOST_LOCKS.setdefault(host, threading.Lock())


def _fetch_workday(entry: tuple, http: Http, sleep: Callable, expired: Callable,
                   remaining: Callable | None = None) -> tuple:
    """One tenant host is never hit by two workers at once (a tenant can list several sites)."""
    tenant, wd, site = entry
    with _host_lock(f"{tenant}.{wd}"):
        return _fetch_workday_site(entry, http, sleep, expired, remaining)


def _fetch_workday_site(entry: tuple, http: Http, sleep: Callable, expired: Callable,
                        remaining: Callable | None) -> tuple:
    tenant, wd, site = entry
    url = f"https://{tenant}.{wd}.myworkdayjobs.com/wday/cxs/{tenant}/{site}/jobs"
    rows, offset, total, first = [], 0, None, 0
    for _ in range(WORKDAY_MAX_PAGES):
        status, data = _request(http, sleep, "POST", url, {"appliedFacets": {}, "limit": WORKDAY_PAGE,
                                                           "offset": offset, "searchText": "intern"}, remaining)
        if offset == 0:
            first = status
        if status != 200 or not isinstance(data, dict):
            break
        page = data.get("jobPostings") or []
        rows += parse_workday(tenant, wd, site, data)
        if total is None:
            total = data.get("total") or 0
        offset += WORKDAY_PAGE
        if not page or offset >= total or expired():
            break
    return first, rows


# ---- US-only heuristic (port of isUSLocation in ats-boards-search/cli/src/helpers.ts) ---------------------------
US_STATES = {
    "AL": "alabama", "AK": "alaska", "AZ": "arizona", "AR": "arkansas", "CA": "california", "CO": "colorado",
    "CT": "connecticut", "DE": "delaware", "FL": "florida", "GA": "georgia", "HI": "hawaii", "ID": "idaho",
    "IL": "illinois", "IN": "indiana", "IA": "iowa", "KS": "kansas", "KY": "kentucky", "LA": "louisiana",
    "ME": "maine", "MD": "maryland", "MA": "massachusetts", "MI": "michigan", "MN": "minnesota",
    "MS": "mississippi", "MO": "missouri", "MT": "montana", "NE": "nebraska", "NV": "nevada",
    "NH": "new hampshire", "NJ": "new jersey", "NM": "new mexico", "NY": "new york", "NC": "north carolina",
    "ND": "north dakota", "OH": "ohio", "OK": "oklahoma", "OR": "oregon", "PA": "pennsylvania",
    "RI": "rhode island", "SC": "south carolina", "SD": "south dakota", "TN": "tennessee", "TX": "texas",
    "UT": "utah", "VT": "vermont", "VA": "virginia", "WA": "washington", "WV": "west virginia",
    "WI": "wisconsin", "WY": "wyoming", "DC": "district of columbia",
}
US_CITIES = (
    "new york", "nyc", "san francisco", "sf", "bay area", "south sf", "los angeles", "seattle",
    "boston", "chicago", "austin", "palo alto", "mountain view", "san jose", "santa clara",
    "sunnyvale", "redwood city", "menlo park", "fremont", "el segundo", "foster city", "pittsburgh",
    "detroit", "houston", "dallas", "denver", "boulder", "miami", "atlanta", "berkeley", "oakland",
    "irvine", "san diego", "everett", "cambridge, ma", "remote - us", "remote (us)", "remote, us",
)
_US_WORD = re.compile(r"\b(united states|usa|u\.s\.a?\.?)\b")
_US_TOKEN = re.compile(r"(^|[\s,(-])us($|[\s,)-])")


# Places outside the US. "Remote, Netherlands" or "Bangalore, IN" (IN = Indiana) must not read as US: a foreign
# name overrides weak evidence (a 2-letter state code or a city name); an explicit "US"/"United States" or a full
# state name still wins ("Remote - US or Canada").
FOREIGN_RE = re.compile(
    r"(?<![a-z])(?:canada|mexico|brazil|argentina|chile|colombia|peru|united kingdom|uk|england|scotland|wales|"
    r"ireland|france|germany|deutschland|spain|portugal|italy|netherlands|belgium|luxembourg|switzerland|austria|"
    r"denmark|sweden|norway|finland|poland|czech\w*|slovakia|hungary|romania|bulgaria|greece|turkey|t\u00fcrkiye|"
    r"israel|egypt|south africa|kenya|nigeria|saudi arabia|uae|united arab emirates|qatar|india|pakistan|china|"
    r"hong kong|taiwan|japan|korea|singapore|malaysia|thailand|vietnam|philippines|indonesia|australia|"
    r"new zealand|kazakhstan|ukraine|serbia|croatia|lithuania|latvia|estonia|london|paris|munich|m\u00fcnchen|"
    r"munchen|berlin|dublin|madrid|barcelona|tokyo|osaka|shanghai|beijing|bangalore|bengaluru|mumbai|hyderabad|"
    r"toronto|montreal|vancouver|quebec|ontario|alberta)(?![a-z])", re.I)


def is_us_location(loc: str | None) -> bool:
    if not loc:
        return False
    low = loc.lower()
    if _US_WORD.search(low) or _US_TOKEN.search(low):
        return True
    foreign = bool(FOREIGN_RE.search(low))
    for abbr, name in US_STATES.items():
        if not foreign and re.search(rf"(,|\s)\s*{abbr}(\b|$)", loc):
            return True
        if re.search(rf"\b{name}\b", low) and not (name == "georgia" and "tbilisi" in low):
            return True
    return not foreign and any(c in low for c in US_CITIES)


# ---- the sweep -------------------------------------------------------------------------------------------------
def _pump(tasks: list, workers: int, expired: Callable, work: Callable, on_done: Callable) -> None:
    """Run work(task) on a bounded pool, submitting lazily so a spent budget stops new work at once."""
    it = iter(tasks)
    with ThreadPoolExecutor(max_workers=workers) as pool:
        pending: dict = {}
        while True:
            while len(pending) < workers * 2 and not expired():
                t = next(it, None)
                if t is None:
                    break
                pending[pool.submit(work, t)] = t
            if not pending:
                return
            done, _ = wait(pending, return_when=FIRST_COMPLETED)
            for f in done:
                t = pending.pop(f)
                try:
                    on_done(t, *f.result())
                except Exception:  # noqa: BLE001 - one bad board never aborts the sweep
                    pass


def sweep(cache_dir: Path, budget_s: float = DEFAULT_BUDGET_S, http: Http = urllib_http,
          now: Callable = time.time, sleep: Callable = time.sleep, monotonic: Callable = time.monotonic) -> tuple:
    """Return (rows, info). rows: {company,title,location,url,source:"sweep",source_id,date}; info: per-ATS counts."""
    start = monotonic()
    expired = lambda: monotonic() - start >= budget_s  # noqa: E731
    remaining = lambda: budget_s - (monotonic() - start)  # noqa: E731
    cache_dir = Path(cache_dir)
    dead = DeadBoards(cache_dir / "sweep-dead-boards.json", now)
    info = {a: {"attempted": 0, "ok": 0, "dead": 0, "skipped_dead": 0, "error": 0}
            for a in ("greenhouse", "lever", "ashby", "workday")}
    info["timed_out"] = False
    rows: dict = {}

    simple, wd_tasks = [], []
    lists = {n: load_list(n, cache_dir, http, now) for n in ("greenhouse", "lever", "ashby", "workday")}
    cols = [[("%s" % a, s) for s in lists[a] if isinstance(s, str) and SLUG_RE.match(s)]
            for a in ("greenhouse", "lever", "ashby")]
    for i in range(max((len(c) for c in cols), default=0)):          # interleave so a cut budget still samples all three
        simple += [c[i] for c in cols if i < len(c)]
    wd_tasks = workday_entries(lists["workday"])

    def account(ats, key, status, found):
        st = info[ats]
        st["attempted"] += 1
        dead.record(key, status)
        if status == 200:
            st["ok"] += 1
            for r in found:
                rows.setdefault(r["url"], r)
        elif status == 404:
            st["dead"] += 1
        else:
            st["error"] += 1

    def prune(ats, key):
        if dead.skip(key):
            info[ats]["skipped_dead"] += 1
            return False
        return True

    simple = [t for t in simple if prune(t[0], f"{t[0]}|{t[1]}")]
    wd_tasks = [t for t in wd_tasks if prune("workday", "workday|" + "|".join(t))]

    lock = threading.Lock()

    def done_simple(task, status, found):
        with lock:
            account(task[0], f"{task[0]}|{task[1]}", status, found)

    def done_wd(task, status, found):
        with lock:
            account("workday", "workday|" + "|".join(task), status, found)

    t_simple = threading.Thread(target=_pump, args=(
        simple, SINGLE_HOST_WORKERS, expired, lambda t: _fetch_simple(t[0], t[1], http, sleep, remaining), done_simple))
    t_wd = threading.Thread(target=_pump, args=(
        wd_tasks, WORKDAY_WORKERS, expired, lambda t: _fetch_workday(t, http, sleep, expired, remaining), done_wd))
    t_simple.start()
    t_wd.start()
    t_simple.join()
    t_wd.join()
    info["timed_out"] = expired()
    dead.save()
    return list(rows.values()), info
