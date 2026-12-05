"""Entry point.
  python3 -m autopilot.run                     # full daily run
  python3 -m autopilot.run --dry-run           # everything up to the filled-form screenshot
  python3 -m autopilot.run --cap 3             # override the daily submission cap
  python3 -m autopilot.run --only URL --company NAME --title TITLE   # one posting (rollout testing)
A file autopilot/PAUSE makes every run a dry run."""
import argparse
import errno
import fcntl
import functools
import json
import os
import sys
from datetime import date

from autopilot.adapters import get_adapter
from autopilot.adapters.base import Park
from autopilot.adapters.workday import Workday
from autopilot.browser import open_browser
from autopilot.caps import load_caps
from autopilot.claude_stage import run_stage
from autopilot.denylist import DenyList
from autopilot.liveness import check as liveness_check
from autopilot.ledger import Accounts, Seen, Tracker
from autopilot.markers import Markers
from autopilot.models import Candidate
from autopilot.paths import DAILY_CAP, Settings
from autopilot import ask_user
from autopilot.pipeline import Deps, run_all
from autopilot.report import notify, summary_line, write_digest
from autopilot.scrape import bun_runner, scrape


def _take_lock(s) -> int | None:
    """An fd holding an exclusive flock on the lock file, or None while another run holds it. The OS releases the
    lock when the holder exits, however it dies, so there is no stale-lock guessing. The file itself is never
    removed (unlinking would let two runs lock different inodes); the pid inside is for diagnostics only.
    The fd is not inherited by child processes (PEP 446), so a leftover child never keeps the lock."""
    fd = os.open(s.lock, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as e:
        os.close(fd)
        if e.errno in (errno.EWOULDBLOCK, errno.EAGAIN):
            return None
        raise
    os.ftruncate(fd, 0)
    os.write(fd, str(os.getpid()).encode())
    return fd


def _release_lock(fd: int) -> None:
    os.close(fd)                              # closing the last fd drops the flock


def _write_json(path, data) -> str:
    """Bookkeeping for the run folder; a failure is reported, never fatal."""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, indent=1), encoding="utf-8")
        return ""
    except Exception as e:  # noqa: BLE001
        return f"could not write {path.name}: {type(e).__name__}"


def _cap_notes(s, day: str) -> list:
    notes = []
    for ev_path in sorted((s.runs / day).glob("*/evaluation.json")):
        try:
            ev = json.loads(ev_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(ev, dict):
            continue
        caps = ev.get("caps_found")
        for c in caps if isinstance(caps, list) else []:
            quote = c.get("quote", "") if isinstance(c, dict) else ""
            if isinstance(c, dict) and c.get("scope") == "role":
                notes.append(f"{ev_path.parent.name}: posting states a per-role limit ({quote}) - no cap entry needed")
            else:
                notes.append(f"{ev_path.parent.name}: posting states a company cap ({quote}) - "
                             f"recorded in autopilot/company-caps.json")
        if ev.get("gpa_flag"):
            notes.append(f"{ev_path.parent.name}: posting states a GPA minimum (if applied, a screen-out is possible)")
    return notes


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="autopilot.run")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--cap", type=int)
    ap.add_argument("--only")
    ap.add_argument("--company")
    ap.add_argument("--title")
    ap.add_argument("--headed", action="store_true", help="show the browser window")
    ap.add_argument("--drafts", type=int, help="most new drafts this run (a quick test: --drafts 3)")
    ap.add_argument("--evals", type=int, help="most evaluations this run")
    ap.add_argument("--reuse-candidates", action="store_true",
                    help="skip scraping; use today's runs/<date>/candidates.json")
    args = ap.parse_args(argv)
    if args.only and not (args.company and args.title):
        ap.error("--only needs --company and --title")

    s = Settings.default()
    s.dry_run = args.dry_run or s.pause.exists()
    s.daily_cap = args.cap if args.cap is not None else DAILY_CAP
    s.headed = args.headed
    from autopilot import pipeline as _pl
    if args.drafts is not None:
        _pl.DRAFT_CAP = args.drafts
    if args.evals is not None:
        _pl.EVAL_CAP = args.evals
    s.runs.mkdir(parents=True, exist_ok=True)
    try:
        lock = _take_lock(s)
    except OSError as e:
        notify("Internship autopilot FAILED", f"could not take the run lock: {type(e).__name__}"[:150])
        raise
    if lock is None:
        print("another autopilot run is in progress", file=sys.stderr)
        notify("Internship autopilot", "skipped: previous run still going")
        return 1
    today = date.today()
    seen = None
    try:
        seen = Seen(s.seen)
        Workday.reset_run()
        tracker, deny, runner = Tracker(s.tracker), DenyList.load(s), bun_runner(s.root)
        if args.only:
            cands = [Candidate(company=args.company, title=args.title, location="", url=args.only,
                               source="manual", source_id=args.only)]
            stats = {"manual": 1}
        elif args.reuse_candidates:
            # Re-use today's saved scrape; keep only jobs not settled yet (unseen, or seen only as an error).
            saved = json.loads((s.runs / today.isoformat() / "candidates.json").read_text())
            cands = [c for c in (Candidate.from_dict(d) for d in saved)
                     if not seen.has(c.key) or seen.retryable(c.key)]
            stats = {"reused": len(saved), "unsettled": len(cands)}
        else:
            cands, stats = scrape(s, runner, tracker, seen, deny)
        notes, profile = [], None
        problem = None if args.reuse_candidates else _write_json(
            s.runs / today.isoformat() / "candidates.json", [c.to_dict() for c in cands])
        if problem:
            notes.append(problem)
        try:
            from autopilot.adapters.workday import load_profile
            profile = load_profile(s.autopilot / "profile.json")
        except (Park, OSError, ValueError, KeyError) as e:
            notes.append(f"Workday paused: {e}")
        from autopilot.gmail import find_verification_link
        outcomes, close_note = None, ""
        try:
            with open_browser(s) as ctx:
                deps = Deps(settings=s, tracker=tracker, seen=seen, deny=deny, caps=load_caps(s.caps_file),
                            markers=Markers(s.autopilot / "markers"), accounts=Accounts(s.accounts), runner=runner,
                            claude=functools.partial(run_stage, s), browser=ctx, adapter_for=get_adapter,
                            find_link=find_verification_link, today=today, liveness=liveness_check, profile=profile,
                            ask=functools.partial(ask_user.ask, base=s.autopilot, dry_run=s.dry_run))
                try:
                    ask_user.collect_late_replies(base=s.autopilot)
                except Exception as e:  # noqa: BLE001 - late replies are a bonus; never block the run
                    notes.append(f"late replies not collected: {type(e).__name__}")
                outcomes = run_all(deps, cands, stats)
        except Exception as e:  # noqa: BLE001 - a failure closing the browser must not lose the run's outcomes
            if outcomes is None:
                raise
            close_note = f" (browser close failed: {type(e).__name__})"
        label = " (dry run)" if s.dry_run else ""
        summary = summary_line(outcomes) + close_note
        try:
            notes += _cap_notes(s, today.isoformat())
            digest = s.runs / today.isoformat() / "digest.md"
            write_digest(digest, today, outcomes, stats, notes)
            print(digest)
        except Exception as e:  # noqa: BLE001 - the pipeline ran; never discard its outcomes over the digest
            summary += f" (digest failed: {type(e).__name__})"
            print(f"{today.isoformat()} {summary}")
            for o in outcomes:
                print(f"  {o.status}: {o.company} - {o.title} {o.reason}"[:300])
        notify("Internship autopilot" + label, summary)
        return 0
    except Exception as e:
        notify("Internship autopilot FAILED", f"{type(e).__name__}: {e}"[:150])
        raise
    finally:
        try:
            if seen is not None:
                seen.save()
        finally:
            _release_lock(lock)


if __name__ == "__main__":
    sys.exit(main())
