"""Make Workday accounts only, in a visible browser. Never fills in or submits an application.

  python -m autopilot.make_accounts [--count N] [--list]

Companies with the most waiting jobs go first. A company that shows a bot check, or never confirms the sign-up, is
left for the candidate: nothing here works around one. Stops after two unconfirmed sign-ups in a row or if autopilot/PAUSE exists.
"""
import argparse
import sys
from collections import Counter
from datetime import datetime

from autopilot.adapters.base import Park
from autopilot.ats import workday_tenant
from autopilot.ledger import Accounts, Tracker, _status
from autopilot.paths import Settings

DAY_LIMIT = 25
WAITING = ("needs account", "account needed")
DEAD = ("posting closed", "skipped:", "; skipped", "user: skip", "veto", "VERIFY MANUALLY", "already applied")
STOP_AFTER = 2


def mailed_tenants(service) -> set:
    """Tenants that ever mailed the candidate from Workday: an account probably exists already."""
    from email.utils import parseaddr
    out, token = set(), None
    while True:
        res = service.users().messages().list(userId="me", q="from:myworkday.com OR from:otp.workday.com",
                                              maxResults=200, pageToken=token).execute()
        for m in res.get("messages") or []:
            d = service.users().messages().get(userId="me", id=m["id"], format="metadata",
                                               metadataHeaders=["From"]).execute()
            for h in d["payload"]["headers"]:
                out.add(parseaddr(h["value"])[1].lower().partition("@")[0])
        token = res.get("nextPageToken")
        if not token:
            return out


def pick(rows: list, known: set) -> list:
    """[(tenant, jobs, url)], most jobs first, for tenants not in `known`."""
    jobs, urls = Counter(), {}
    for r in rows:
        notes, t = r.get("notes") or "", workday_tenant(r.get("source") or "")
        if (_status(r.get("status")) != "drafted" or not t or t in known
                or not any(w in notes for w in WAITING) or any(d in notes for d in DEAD)):
            continue
        jobs[t] += 1
        urls.setdefault(t, r["source"])
    return [(t, n, urls[t]) for t, n in jobs.most_common()]


def made_today(accounts, today: str) -> int:
    return sum(1 for r in accounts._all() if r["created"] == today)


def run(todo, accounts, make, paused=lambda: False) -> list:
    """Try each tenant with make(url); [(tenant, jobs, status, why)]. `make` only opens the sign-in step."""
    out, bad = [], 0
    for tenant, n, url in todo:
        if paused():
            break
        try:
            make(url)
            why = ""
        except Park as e:
            why = str(e)
        except Exception as e:  # noqa: BLE001 - one broken page never stops the batch
            why = f"{type(e).__name__}: {str(e)[:120]}"
        status = (accounts.get(tenant) or {}).get("status", "not made")
        out.append((tenant, n, status, why))
        print(f"{tenant} ({n} jobs): {status} {why}", flush=True)
        bad = bad + 1 if status == "create-unconfirmed" else 0
        if bad >= STOP_AFTER:
            print("stopped: two sign-ups in a row were not confirmed", flush=True)
            break
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="autopilot.make_accounts")
    ap.add_argument("--count", type=int, default=5)
    ap.add_argument("--list", action="store_true")
    a = ap.parse_args(argv)
    from autopilot import gmail
    s = Settings.default()
    s.headed = True
    accounts, today = Accounts(s.accounts), datetime.now().date().isoformat()
    service = gmail._service()
    if service is None:
        print("Gmail is not connected: no way to read verification links")
        return 1
    known = {r["tenant"] for r in accounts._all()} | mailed_tenants(service)
    todo = pick(Tracker(s.tracker).rows(), known)[:min(a.count, max(0, DAY_LIMIT - made_today(accounts, today)))]
    for t, n, url in todo:
        print(f"next: {t} ({n} jobs) {url}", flush=True)
    if a.list or s.pause.exists():
        return 0
    from autopilot.adapters.workday import Workday, load_profile
    from autopilot.browser import open_browser
    from autopilot.run import _release_lock, _take_lock
    lock = _take_lock(s)
    if lock is None:
        print("another autopilot run is going; try later")
        return 1
    try:
        shots = s.runs / today / "accounts"
        shots.mkdir(parents=True, exist_ok=True)
        with open_browser(s) as ctx:
            def make(url):
                page, w = ctx.new_page(), Workday()
                w.deps = {"accounts": accounts, "find_link": gmail.find_verification_link,
                          "profile": load_profile(s.autopilot / "profile.json"), "files": {}}
                try:
                    w.open(page, url)
                finally:
                    try:
                        page.screenshot(path=str(shots / f"{workday_tenant(url)}.png"), full_page=True)
                    except Exception:  # noqa: BLE001 - a screenshot is a bonus
                        pass
                    page.close()
            run(todo, accounts, make, s.pause.exists)
    finally:
        _release_lock(lock)
    return 0


if __name__ == "__main__":
    sys.exit(main())
