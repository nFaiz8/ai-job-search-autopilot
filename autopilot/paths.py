"""Every path and constant the autopilot uses. Tests build Settings.for_root(tmp)."""
import os
from dataclasses import dataclass
from pathlib import Path

from autopilot import candidate

# Search-only mode (OFF by default): scrape and score postings, record the ones that pass in autopilot/found.json and
# stop. Nothing is drafted, filled or submitted and run_daily.sh skips the Chrome stage. Turn it on with
# AUTOPILOT_SEARCH_ONLY=1 in the environment (see SETUP.md); the default run is the normal draft-and-submit flow.
SEARCH_ONLY = os.environ.get("AUTOPILOT_SEARCH_ONLY", "0").strip() == "1"
FIT_THRESHOLD = 45   # was 60 until 2026-11-15: the user wants loosely related engineering internships too
# 2026-11-15 the user said "no daily limit of 20 just apply to everything u can": caps set high enough never to bind.
# Real limits are now Claude usage and time (~8 min per draft).
DAILY_CAP = 10_000
EVAL_CAP = 10_000      # evaluations per run
DRAFT_CAP = 10_000     # drafts per run
# 2026-11-15 user: "can we not do them all concurrently?" Evaluations and drafts are separate `claude -p` runs and
# go in parallel; submits stay one at a time (one Playwright browser). Batches keep submits flowing during a long run.
EVAL_WORKERS = 6
DRAFT_WORKERS = 4
BATCH_SIZE = 24
AUTO_ATS = frozenset({"greenhouse", "smartrecruiters", "workday"})
# Submitted from the real-Chrome stage instead (career-ops field notes, 2026-11-15): Lever answers a scripted
# checkbox/radio click with hCaptcha, and Ashby rejects automated-browser submissions as spam.
CHROME_ATS = frozenset({"lever", "ashby"})
APPLY_EMAIL = candidate.apply_email()     # candidate.email in profile.json, else $AUTOPILOT_APPLY_EMAIL
TINYTEX_BIN = Path.home() / "Library/TinyTeX/bin/universal-darwin"


@dataclass
class Settings:
    root: Path
    tracker: Path
    autopilot: Path
    seen: Path
    accounts: Path
    caps_file: Path
    runs: Path
    logs: Path
    browser_profile: Path
    pause: Path
    lock: Path
    submit: Path
    archive: Path
    deny_simplify: Path
    eval_framework: Path
    found: Path                    # search-only ledger (found.py)
    workday_companies: Path        # optional curated Workday sites (workday_search.py); a missing file means none
    source_cache: Path             # posting text for the keyed sources (usajobs_search.py)
    simplify_cli: str = ".agents/skills/simplify-internships-search/cli/src/cli.ts"
    ats_cli: str = ".agents/skills/ats-boards-search/cli/src/cli.ts"
    claude_bin: str = "claude"
    daily_cap: int = DAILY_CAP
    dry_run: bool = False
    headed: bool = False           # show the browser window (default: Chromium's new headless mode, no window)

    @classmethod
    def for_root(cls, root: Path) -> "Settings":
        root = Path(root)
        ap = root / "autopilot"
        return cls(
            root=root, tracker=root / "job_search_tracker.csv", autopilot=ap,
            seen=ap / "seen.json", accounts=ap / "accounts.csv", caps_file=ap / "company-caps.json",
            runs=ap / "runs", logs=ap / "logs", browser_profile=ap / ".browser-profile",
            pause=ap / "PAUSE", lock=ap / ".lock", submit=root / "submit",
            archive=root / "documents" / "applications",
            deny_simplify=root / ".agents/skills/simplify-internships-search/deny-companies.json",
            eval_framework=root / ".claude/skills/job-application-assistant/04-job-evaluation.md",
            found=ap / "found.json", workday_companies=ap / "workday-companies.json",
            source_cache=ap / "source-cache.json",
        )

    @classmethod
    def default(cls) -> "Settings":
        return cls.for_root(Path(__file__).resolve().parent.parent)
