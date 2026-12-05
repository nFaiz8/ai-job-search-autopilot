"""Get the posting text for evaluation and drafting. Structured APIs first, browser as fallback."""
import re

from autopilot.ats import detect_ats

API_ATS = {"greenhouse", "lever", "ashby"}
MAX_CHARS = 40000


def _cap(text: str) -> str:
    return text if len(text) <= MAX_CHARS else text[:MAX_CHARS] + "\n\n[posting truncated]"


def fetch_posting(settings, cand, runner, browser_text=None) -> str:
    if cand.source == "ats-boards":
        if cand.source_id.startswith("-"):
            raise RuntimeError(f"refusing source_id that looks like a flag: {cand.source_id}")
        return _cap(runner([settings.ats_cli, "detail", cand.source_id, "--format", "plain"]))
    if cand.source == "workday":       # curated Workday site (workday_search.py): the CXS API has the full text
        from autopilot import workday_search
        return _cap(workday_search.fetch_detail(cand.source_id, companies=workday_search.load_companies(
            settings.workday_companies)))
    if cand.source == "usajobs":       # the search response is cached by scrape(); else the public page
        from autopilot import usajobs_search
        return _cap(usajobs_search.fetch_detail(cand.source_id, settings.source_cache))
    ats = detect_ats(cand.url)
    if ats in API_ATS:
        try:
            return _cap(runner([settings.ats_cli, "detail", cand.url, "--format", "plain"]))
        except Exception:
            # The CLI only knows the US-hosted APIs: an EU-hosted board (jobs.eu.lever.co) reads as "not found".
            if browser_text is None:
                raise
    if browser_text is None:
        raise RuntimeError(f"no browser available to fetch {cand.url}")
    header = f"{cand.title}\n{cand.company}\n{cand.location}\n{cand.url}\n\n"
    # Lever's /apply page is the form alone; the description is on the posting page.
    page = re.sub(r"/apply/?(?=$|[?#])", "", cand.url) if ats == "lever" else cand.url
    return _cap(header + browser_text(page))
