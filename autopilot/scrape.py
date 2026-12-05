"""Stage 1: pull candidates from both search CLIs, normalize, dedupe."""
import json
import logging
import os
import re
import subprocess
import tempfile
from datetime import date
from pathlib import Path
from typing import Callable

from autopilot import sweep as sweep_mod
from autopilot.ats import greenhouse_job, posting_id, posting_keys
from autopilot.ledger import norm_url
from autopilot.models import Candidate
from autopilot.source_cache import SourceCache

log = logging.getLogger(__name__)

SWEEP = True   # third source: every Greenhouse/Lever/Ashby/Workday board (autopilot/sweep.py); False = off
Runner = Callable[[list], str]
PAGE_SIZE = 200
# Both CLIs are asked for everything open (no keyword filter, no --jobage) and the title filter below decides.
# Both sources list only open postings and seen.json skips anything already decided, so an age cut only threw away
# open roles (it dropped 85 of 111 ATS matches on 2026-11-15).
SIMPLIFY_ARGS = ["search", "-l", "US", "--exclude-advanced-degree", "--format", "json"]
ATS_ARGS = ["search", "--all", "--intern", "--year", "2027", "-l", "US", "--format", "json"]

# User rule 2026-11-15: any engineering internship that is loosely related to EE, internships only.
_W = r"(?<![a-z])(?:%s)(?![a-z])"
CORE_RE = re.compile(_W % (
    r"electrical|electronics?|hardware|embedded|firmware|power|analog|circuits?|pcb|fpga|asic|rf|silicon|"
    r"mixed[- ]signal|signal integrity|avionics|mechatronics?|controls?|test|validation|verification|"
    r"semiconductors?|battery|batteries|motors?|sensors?|photonics?|instrumentation|devices?|ee|ece|boards?|"
    r"harness|characterization|robotics?"), re.I)
LOOSE_RE = re.compile(_W % (
    r"engineer|engineers|engineering|technician|r&d|mechanical|manufacturing|systems|reliability|quality|"
    r"integration|automation|aerospace|propulsion|vehicle|product design|technology development"), re.I)
SKIP_RE = re.compile(_W % (
    r"software|swe|data|machine learning|ml|ai|quant\w*|trading|trader|product manage\w*|program manage\w*|"
    r"project manage\w*|ux|ui|graphics?|marketing|finance|financial|accounting|sales|business|web|full[- ]?stack|"
    r"front[- ]?end|back[- ]?end|cloud|devops|security|cyber\w*|it|information systems|research scientist|phd|"
    r"animation|games?|civil|structural|chemical|biolog\w*|environmental|industrial design|supply chain|"
    r"social media|recruit\w*|legal|policy|analyst|analytics"), re.I)
NOT_INTERN_RE = re.compile(_W % r"new grad|full[- ]time|apprentice\w*|fellow\w*", re.I)


def relevance(title: str, section: str = ""):
    """0 = core EE title, 1 = loosely related engineering, None = not a target."""
    if NOT_INTERN_RE.search(title):
        return None
    if CORE_RE.search(title):
        return 0
    if SKIP_RE.search(title):
        return None
    if LOOSE_RE.search(title) or section == "Hardware Engineering":
        return 1
    return None


CANON = {
    "greenhouse": "https://job-boards.greenhouse.io/{slug}/jobs/{pid}",
    "lever": "https://jobs.lever.co/{slug}/{pid}",
    "ashby": "https://jobs.ashbyhq.com/{slug}/{pid}",
}


def bun_runner(root: Path) -> Runner:
    def run(args: list) -> str:
        # stdout goes to a file, not a pipe: bun's output was cut off at 64 KiB when read through a pipe.
        with tempfile.TemporaryFile() as out:
            try:
                subprocess.run(["bun", "run", *args], cwd=root, stdout=out, stderr=subprocess.PIPE,
                               timeout=600, check=True)
            except subprocess.CalledProcessError as e:
                err = (e.stderr or b"").decode("utf-8", "replace")[-2000:]
                raise RuntimeError(f"bun run {' '.join(args)} exited {e.returncode}: {err}") from e
            out.seek(0)
            return out.read().decode("utf-8")
    return run


def _all_pages(runner: Runner, cli: str, args: list) -> list:
    out, page = [], 1
    while True:
        data = json.loads(runner([cli, *args, "--page", str(page), "--page-size", str(PAGE_SIZE)]))
        rows = data.get("results", [])
        out.extend(rows)
        total = data.get("meta", {}).get("totalMatches", 0)
        if not rows or page * PAGE_SIZE >= total:
            return out
        page += 1


def _from_ats_boards(r: dict) -> Candidate:
    ats, slug, pid = (r["id"].split(":", 2) + ["", ""])[:3]
    url = CANON[ats].format(slug=slug, pid=pid) if ats in CANON else r.get("url", "")
    return Candidate(company=r["company"], title=r["title"], location=r.get("location", ""), url=url,
                     source="ats-boards", source_id=r["id"], date=r.get("date"))


def _from_simplify(r: dict) -> Candidate:
    return Candidate(company=r["company"], title=r["title"], location=r.get("location", ""), url=r["url"],
                     source="simplify", source_id=r["id"], date=r.get("date"))


def _from_sweep(r: dict) -> Candidate:
    return Candidate(company=r["company"], title=r["title"], location=r.get("location", ""), url=r["url"],
                     source="sweep", source_id=r["source_id"], date=r.get("date"))


def _not_abroad(location: str) -> bool:
    """Lenient US check for the curated Workday and USAJobs sources: unknown or generic locations ("3 Locations")
    pass; a location naming only places outside the US ("Remote, Netherlands") does not."""
    loc = (location or "").strip()
    return not loc or sweep_mod.is_us_location(loc) or not sweep_mod.FOREIGN_RE.search(loc.lower())


def _workday(settings, http) -> tuple:
    """(candidates, stats) from the curated Workday sites in autopilot/workday-companies.json (empty by default, so
    nothing happens until sites are added); AUTOPILOT_WORKDAY=0 skips the source. Never raises."""
    zero = {"workday": 0, "workday_sites_failed": 0, "workday_sites_partial": 0}
    if os.environ.get("AUTOPILOT_WORKDAY", "1").strip() == "0":
        return [], zero
    try:
        from autopilot import workday_search
        companies = workday_search.load_companies(settings.workday_companies)
        if not companies:
            return [], zero
        return workday_search.search_all(companies, http)
    except Exception as e:  # noqa: BLE001 - an optional source must never take down the proven ones
        log.warning("workday: source failed: %s: %s", type(e).__name__, e)
        return [], {**zero, "workday_sites_failed": 1}


def _usajobs(http, creds_fn, details: dict) -> tuple:
    """(candidates, stats) from USAJobs (federal student trainee / Pathways engineering postings). Skipped with one
    log line when there are no credentials (autopilot/usajobs.json or Keychain); AUTOPILOT_USAJOBS=0 turns it off.
    A failure of any kind only becomes stats."""
    zero = {"usajobs": 0, "usajobs_failed": 0, "usajobs_skipped": 0}
    if os.environ.get("AUTOPILOT_USAJOBS", "1").strip() == "0":
        return [], zero
    try:
        from autopilot import usajobs_search
        creds = (creds_fn or usajobs_search.get_credentials)()
        if not creds:
            log.info("usajobs: no credentials (autopilot/usajobs.json or Keychain), source skipped")
            return [], {**zero, "usajobs_skipped": 1}
        return usajobs_search.search_all(creds, http, details=details)
    except Exception as e:  # noqa: BLE001
        log.warning("usajobs: source failed: %s", type(e).__name__)
        return [], {**zero, "usajobs_failed": 1}


_CO_NOISE = re.compile(r"\b(?:inc|llc|corp|corporation|co|company|ltd|plc|the|group|holdings|usa|us)\b")


def _norm_co(name: str) -> str:
    return " ".join(_CO_NOISE.sub(" ", re.sub(r"[^a-z0-9]+", " ", (name or "").lower())).split())


def _norm_title(title: str) -> str:
    return " ".join(re.sub(r"[^a-z0-9]+", " ", (title or "").lower()).split())


def _sweep_denied(deny, company: str) -> bool:
    """Sweep rows carry a board slug when the ATS gives no company name ("rocketlab"), which the spaced deny names
    never match. Also compare with spaces removed so a defense board cannot slip through on its slug."""
    if deny.is_denied(company):
        return True
    flat = re.sub(r"[^a-z0-9]", "", company.lower())
    return any(len(d) >= 5 and flat.startswith(d.replace(" ", "")) for d in deny.names)


def _sweep_rows(settings) -> list:
    if not SWEEP:
        return []
    try:
        rows, _ = sweep_mod.sweep(settings.autopilot / ".cache")
    except Exception:  # noqa: BLE001 - the third source must never take down the two proven ones
        return []
    return [r for r in rows if sweep_mod.is_us_location(r.get("location"))]


def scrape(settings, runner: Runner, tracker, seen, deny, workday_http=None, usajobs_http=None,
           usajobs_creds=None) -> tuple:
    ats_rows = _all_pages(runner, settings.ats_cli, ATS_ARGS)
    simplify_rows = _all_pages(runner, settings.simplify_cli, SIMPLIFY_ARGS)
    sweep_rows = _sweep_rows(settings)
    workday_cands, workday_stats = _workday(settings, workday_http)
    details: dict = {}
    usajobs_cands, usajobs_stats = _usajobs(usajobs_http, usajobs_creds, details)
    optional = {**workday_stats, **usajobs_stats}
    stats = {"sweep": len(sweep_rows), "simplify": len(simplify_rows), "ats_boards": len(ats_rows), "denied": 0,
             "known": 0, "new": 0, "off_target": 0}
    if workday_cands or usajobs_cands or any(optional.values()):   # untouched unless an optional source is in use
        stats.update(optional, cross_source_dupes=0, off_location=0)
    known_keys, known_urls = tracker.keys(), tracker.sources()
    known_ids = tracker.posting_ids() | {g for u in known_urls for g in [greenhouse_job(u)] if g}
    # A posting already decided under another key (another title or URL form) is not new either.
    seen_ids: dict = {}
    for k, v in seen.data.items():
        for pid in (posting_keys(v.get("url")) if isinstance(v, dict) and not seen.retryable(k) else ()):
            seen_ids.setdefault(pid, set()).add(k)
    picked, by_url, by_key, by_id = [], set(), set(), set()
    # ats-boards first: it has full descriptions via `detail`, so it wins cross-source ties. Then a URL the autopilot
    # can submit beats another form of the same posting it cannot (a company page wrapping a Greenhouse board).
    rank: dict = {}
    found = []
    for c, section in ([(_from_ats_boards(r), "") for r in ats_rows]
                       + [(c, "") for c in workday_cands]
                       + [(_from_simplify(r), r.get("section", "")) for r in simplify_rows]
                       + [(_from_sweep(r), "") for r in sweep_rows]
                       + [(c, "") for c in usajobs_cands]):
        rel = relevance(c.title, section)
        if rel is None:
            stats["off_target"] += 1
            continue
        if c.source in ("workday", "usajobs") and not _not_abroad(c.location):
            stats["off_location"] = stats.get("off_location", 0) + 1
            continue
        rank[id(c)] = rel
        found.append(c)
    if usajobs_cands:
        # A USAJobs posting of an employer already read from its own ATS is dropped: the ATS copy has the full text
        # and an apply form.
        direct = {(_norm_co(c.company), _norm_title(c.title)) for c in found if c.source != "usajobs"}
        kept = [c for c in found
                if c.source != "usajobs" or (_norm_co(c.company), _norm_title(c.title)) not in direct]
        stats["cross_source_dupes"] = len(found) - len(kept)
        found = kept
    if details:   # USAJobs has no detail endpoint: keep the search response's text for the evaluation stage
        cache = SourceCache(settings.source_cache)
        for c in found:
            if c.source_id in details:
                cache.put(c.source_id, details[c.source_id])
        try:
            cache.save()
        except OSError as e:
            log.warning("source cache not saved: %s", e)
    for c in sorted(found, key=lambda c: posting_id(c.url) is None):
        u, ids = norm_url(c.url), posting_keys(c.url)
        if u in by_url or c.key in by_key or ids & by_id:
            continue
        by_url.add(u)
        by_key.add(c.key)
        by_id |= ids
        if deny.is_denied(c.company) or (c.source == "sweep" and _sweep_denied(deny, c.company)):
            stats["denied"] += 1
            seen.add(c.key, date=date.today().isoformat(), outcome="denied", url=c.url)
            continue
        if c.key in known_keys or u in known_urls or ids & known_ids:
            stats["known"] += 1
            continue
        if seen.has(c.key) and not seen.retryable(c.key):
            continue
        if any(seen_ids.get(i, set()) - {c.key} for i in ids):
            continue
        picked.append(c)
    picked.sort(key=lambda c: rank[id(c)])   # core EE titles are evaluated first when the eval cap bites
    stats["new"] = len(picked)
    seen.save()
    return picked, stats
