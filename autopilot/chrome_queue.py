"""Stage 8: hand the jobs the windowless browser could not finish to a Claude session driving the user's real Chrome.

  python -m autopilot.chrome_queue build [--cap N]     -> writes runs/<today>/chrome-queue.json, prints its path
  python -m autopilot.chrome_queue verify-link <domain> <link_host> <since-iso>
                                                       -> prints a Gmail verification link, or exits 1
  python -m autopilot.chrome_queue record <results.json>
                                                       -> moves submitted jobs to "applied" in the tracker
  python -m autopilot.chrome_queue cap --company C --max N [--window-days D] --quote "<exact words>"
                                                       -> records a company-wide application limit the site stated

Only jobs that were drafted, passed their checklist and were never submit-clicked are queued: a "needs account"
row, or a row parked before any click. A "VERIFY MANUALLY" row may already be submitted and is never queued.
"""
import json
import sys
from datetime import date, datetime
from pathlib import Path

from autopilot.ledger import Tracker, _status
from autopilot.paths import Settings

CHROME_CAP = 15
QUEUE_NOTES = ("needs account", "parked - ")
# "skipped:" = an earlier Chrome pass already ruled the job out (term, duplicate, already applied); "user: skip"
# = the candidate said so. Neither may be re-queued.
# "needs_you:" = a Chrome pass already took the job as far as it can (code screen, account, essay, transcript);
# re-queueing it only re-submits the form and sends another security-code email (2026-11-17, Neuralink).
NEVER = ("VERIFY MANUALLY", "verification failed", "veto", "posting closed", "skipped:", "already applied",
         "user: skip", "; skipped", "needs_you:")
RESULT_STATUSES = {"applied", "needs_you", "skipped", "error"}
# the candidate answered the question, or made the Workday account, a "needs_you" job stopped on (review.faiz.pics,
# autopilot/review_page.py): only a needs_you note written after this marker blocks the job again. Every other NEVER note still blocks for good.
REQUEUED = "requeued from review page"


def _blocked(notes: str) -> bool:
    if any(n in notes for n in NEVER if n != "needs_you:"):
        return True
    return "needs_you:" in (notes.rsplit(REQUEUED, 1)[1] if REQUEUED in notes else notes)


def _slug_folder(settings, row: dict) -> Path | None:
    cv = row.get("cv_file") or ""
    name = Path(cv).stem
    if not name.startswith("main_"):
        return None
    folder = settings.submit / name[len("main_"):]
    return folder if folder.is_dir() else None


def _load_caps(settings) -> dict:
    from autopilot.caps import load_caps
    try:
        return load_caps(settings.caps_file)
    except Exception as e:  # noqa: BLE001 - an unreadable caps file never empties the queue
        print(f"chrome queue: company-caps.json unreadable ({type(e).__name__}); caps not applied", file=sys.stderr)
        return {}


def build(settings, today: date, cap: int = CHROME_CAP, liveness=None, caps: dict | None = None) -> list:
    out = []
    for r in Tracker(settings.tracker).rows():
        notes = r.get("notes", "")
        if _status(r["status"]) != "drafted" or "autopilot" not in notes:
            continue
        if _blocked(notes) or not any(n in notes for n in QUEUE_NOTES):
            continue
        folder = _slug_folder(settings, r)
        if folder is None:
            continue
        pdfs = sorted(p.name for p in folder.glob("*.pdf") if "(" not in p.name)   # "(...)" = kept backups
        if liveness is not None and r.get("source"):
            try:
                closed = liveness(r["source"]) == "closed"
            except Exception:  # noqa: BLE001 - a broken check never drops a job
                closed = False
            if closed:
                # A note, not a status: any status past "drafted" would count as a submission in the company caps.
                Tracker(settings.tracker).upsert({"company": r["company"], "role": r["role"],
                                                  "notes": f"chrome {today.isoformat()} posting closed"})
                continue
        if not pdfs:
            continue
        out.append({"company": r["company"], "role": r["role"], "url": r.get("source", ""),
                    "fit": r.get("fit_rating", ""), "folder": str(folder), "files": pdfs,
                    "why_queued": notes.rsplit(";", 1)[-1].strip()})
    out.sort(key=lambda j: -int(j["fit"]) if str(j["fit"]).isdigit() else 0)
    # A company that states an application limit never gets more queued jobs than it has room for: submissions already
    # in the tracker plus the jobs queued above it in this same build count toward it. No entry = no limit.
    from autopilot.caps import company_cap_ok
    from autopilot.ledger import norm_company
    caps = _load_caps(settings) if caps is None else caps
    tracker, kept, queued = Tracker(settings.tracker), [], {}
    for j in out:
        c = norm_company(j["company"])
        ok, why = company_cap_ok(j["company"], tracker, caps, today, extra=queued.get(c, 0))
        if not ok:
            print(f"chrome queue: dropped {j['company']} - {j['role']}: {why} "
                  f"(incl. {queued.get(c, 0)} already queued)", file=sys.stderr)
            continue
        queued[c] = queued.get(c, 0) + 1
        kept.append(j)
    return kept[:cap]


def write_queue(settings, today: date, cap: int = CHROME_CAP, liveness=None) -> Path:
    path = settings.runs / today.isoformat() / "chrome-queue.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(build(settings, today, cap, liveness), indent=1), encoding="utf-8")
    return path


def record(settings, results_path: Path, today: date) -> dict:
    """Results come from a model run, so they are checked, never trusted: a row moves only when it was queued."""
    queued = json.loads((results_path.parent / "chrome-queue.json").read_text(encoding="utf-8"))
    allowed = {(q["company"], q["role"]) for q in queued}
    counts = {}
    tracker = Tracker(settings.tracker)
    for r in json.loads(results_path.read_text(encoding="utf-8")):
        status = r.get("status")
        if status not in RESULT_STATUSES or (r.get("company"), r.get("role")) not in allowed:
            counts["ignored"] = counts.get("ignored", 0) + 1
            continue
        counts[status] = counts.get(status, 0) + 1
        note = f"chrome {today.isoformat()} {status}: {str(r.get('note', ''))[:200]}"
        row = {"company": r["company"], "role": r["role"], "notes": note}
        if status == "applied":
            row["status"] = "applied"
        tracker.upsert(row)
    return counts


def main(argv: list) -> int:
    s, today = Settings.default(), date.today()
    if argv[:1] == ["build"]:
        cap = int(argv[2]) if argv[1:2] == ["--cap"] else CHROME_CAP
        from autopilot.liveness import check
        print(write_queue(s, today, cap, check))
        return 0
    if argv[:1] == ["verify-link"] and len(argv) == 4:
        from autopilot.gmail import find_verification_link
        link = find_verification_link([argv[1]], datetime.fromisoformat(argv[3]), argv[2], timeout=300)
        if link:
            print(link)
            return 0
        return 1
    if argv[:1] == ["record"] and len(argv) == 2:
        print(json.dumps(record(s, Path(argv[1]), today)))
        return 0
    if argv[:1] == ["cap"]:
        import argparse
        from autopilot.caps import record_cap
        ap = argparse.ArgumentParser(prog="autopilot.chrome_queue cap")
        ap.add_argument("--company", required=True)
        ap.add_argument("--max", type=int, required=True, dest="max_n")
        ap.add_argument("--window-days", type=int, default=None)
        ap.add_argument("--quote", default="")
        try:
            a = ap.parse_args(argv[1:])
        except SystemExit:
            return 2
        got = record_cap(s.caps_file, a.company, a.max_n, a.window_days, a.quote, today)
        if got is None:
            print("cap not recorded", file=sys.stderr)
            return 1
        print(json.dumps({"company": a.company, "max": got[0], "window_days": got[1]}))
        return 0
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
