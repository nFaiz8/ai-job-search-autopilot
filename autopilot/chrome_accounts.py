"""Walk every waiting Workday company in one regular Chrome window; the Workday Auto-Auth extension signs in or signs up.

  python -m autopilot.chrome_accounts [--count N] [--list] [--only a,b]

Opens sign-in pages and emailed verification links. Never fills in or submits an application, never handles a password.
A page that asks for a human check is left for the candidate. Resumable: results in runs/chrome-accounts.csv.
"""
import argparse
import csv
import re
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlparse

from autopilot import gmail
from autopilot.ledger import Accounts, Tracker
from autopilot.make_accounts import pick
from autopilot.paths import Settings

INBOX = Path.home() / "workday-bridge" / "inbox.md"
SKIP = {"leidos", "cubic"}                       # military businesses: the candidate decides
DONE = {"wattswater", "nvidia", "rockwellautomation", "asml", "borgwarner", "analogdevices", "ttc", "hpe", "graco"}
LAST = {"globalfoundries", "stryker", "firstquality", "hitachi", "entegris"}   # tried today: the extension holds a failed site 10 minutes
FINAL = {"known", "signed-in", "unconfirmed", "pending-verify", "consent-needed", "bad-password", "failed", "stuck", "capped", "exists"}
HUMAN = re.compile(r"just a moment|verify you are human|attention required|access denied|captcha", re.I)
STOP_AFTER = 4


def login_url(job: str) -> str:
    u = urlparse(job)
    head = u.path.split("/job/")[0].rstrip("/")
    return f"https://{u.netloc}{head}/login"


def events(text: str, tenant: str) -> list:
    return re.findall(r"`%s` · \*\*([\w-]+)\*\* · (.*)" % re.escape(tenant), text)


def osa(s: str) -> str:
    return subprocess.run(["osascript", "-e", s], capture_output=True, text=True, timeout=30).stdout.strip()


def tell(win: str, body: str) -> str:
    return osa(f'tell application "Google Chrome" to {body} of active tab of window id {win}')


def new_window() -> str:
    """A window behind the candidate's own, giving focus back to whatever was in use."""
    return osa("""set prevApp to path to frontmost application as text
tell application "Google Chrome"
  set n to count of windows
  set mine to 0
  if n > 0 then set mine to id of front window
  set w to make new window
  set wid to id of w
  set bounds of window id wid to {700, 420, 1500, 1000}
  if mine is not 0 then set index of window id mine to 1
end tell
activate application prevApp
return wid as text""")


class WindowGone(Exception):
    pass


def alive(win) -> bool:
    ids = osa('tell application "Google Chrome" to get id of every window')
    return win in [x.strip() for x in ids.split(",")]


def settled(win, tenant, start) -> tuple:
    """A sign-in counts only if the page is still the account page 8 seconds later."""
    time.sleep(8)
    at, ev = tell(win, "get URL"), []
    with INBOX.open("rb") as f:
        f.seek(start)
        ev = events(f.read().decode("utf-8", "replace"), tenant)
    if ev and ev[-1][0] in FINAL - {"signed-in"}:
        return ev[-1][0], ev[-1][1][:160]
    return ("signed-in", "account page") if "userHome" in at else ("unclear", at[:120])


def go(win: str, url: str) -> None:
    """Load url; Chrome can raise the window, so put the candidate's own window and app back in front."""
    osa(f"""set prevApp to path to frontmost application as text
tell application "Google Chrome"
  set mine to id of front window
  set URL of active tab of window id {win} to "{url}"
  repeat 8 times
    delay 0.2
    if (mine as text) is not "{win}" and (id of front window as text) is "{win}" then set index of window id mine to 1
  end repeat
end tell
if (path to frontmost application as text) is not prevApp and prevApp does not contain "Google Chrome" then activate application prevApp""")


def visit(win, tenant, url, wait=100):
    start = INBOX.stat().st_size
    go(win, url)
    t0, last = time.time(), ("", "")
    while time.time() - t0 < wait:
        time.sleep(2)
        with INBOX.open("rb") as f:
            f.seek(start)
            ev = events(f.read().decode("utf-8", "replace"), tenant)
        for e in reversed(ev):
            if e[0] == "signed-in":
                return settled(win, tenant, start)
            if e[0] in FINAL:
                return e[0], e[1][:160]
        last = ev[-1] if ev else last
        if not alive(win):
            raise WindowGone()
        title = tell(win, "get title")
        if HUMAN.search(title):
            return "human-check", title[:80]
        at = tell(win, "get URL")
        if "userHome" in at:
            return settled(win, tenant, start)
    return "no-response", (last[0] + " " + last[1])[:160]


def verify(win, tenant, host, since, timeout=20):
    link = gmail.find_verification_link(sender_domains=["myworkday.com", "otp.workday.com"], since=since,
                                        link_host=host, timeout=timeout)
    if link:
        go(win, link)
        time.sleep(8)
    return bool(link)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--count", type=int, default=0)
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--only", default="")
    ap.add_argument("--signin", action="store_true", help="check accounts by signing in")
    ap.add_argument("--retry", action="store_true", help="ignore the hold on unconfirmed sign-ups")
    a = ap.parse_args(argv)
    s = Settings.default()
    out = s.runs / "chrome-accounts.csv"
    done = {r["tenant"] for r in csv.DictReader(out.open())} if out.exists() else set()
    skip = {r["tenant"] for r in Accounts(s.accounts)._all()} | SKIP | DONE | done
    todo = pick(Tracker(s.tracker).rows(), skip - set(filter(None, a.only.split(","))))
    if a.only:
        todo = [x for x in todo if x[0] in a.only.split(",")]
    todo.sort(key=lambda x: x[0] in LAST)
    if a.count:
        todo = todo[:a.count]
    print(len(todo), "companies", sum(x[1] for x in todo), "jobs", flush=True)
    if a.list:
        return 0
    new = not out.exists()
    win = new_window()
    bad = 0
    later = []
    with out.open("a", newline="") as f:
        w = csv.writer(f)
        if new:
            w.writerow(["tenant", "jobs", "status", "note", "when"])

        def rec(t, n, st, note):
            w.writerow([t, n, st, note, datetime.now().isoformat(timespec="minutes")])
            f.flush()
            print(f"{t} ({n}): {st} {note}", flush=True)
        for t, n, url in todo:
            if s.pause.exists():
                print("paused", flush=True)
                break
            since, login = datetime.now(timezone.utc) - timedelta(hours=5 if a.signin else 0, seconds=30), login_url(url)
            for attempt in (1, 2):
                try:
                    st, note = visit(win, t, login + ("" if a.signin else "#acct-queue-retry" if a.retry else "#acct-queue"), wait=75)
                    break
                except WindowGone:
                    if attempt == 2:
                        print("stopped: the queue window was closed twice", flush=True)
                        return 1
                    win = new_window()
            host = urlparse(login).netloc
            if st == "failed" and re.search(r"verify your account", note, re.I):
                st = "pending-verify"
            if st in ("unconfirmed", "pending-verify"):
                if verify(win, t, host, since):
                    st, note = visit(win, t, login)
                    note = "verified; " + note
                else:   # a duplicate sign-up sends no email: see whether a sign-in works
                    if st == "pending-verify":
                        st, note = visit(win, t, login, wait=60)
                    if st != "signed-in":
                        later.append((t, n, login, host, since))
            if st == "signed-in" and not a.signin and verify(win, t, host, since, timeout=8):
                note += "; verification link opened"
            rec(t, n, st, note)
            bad = bad + 1 if st in ("unconfirmed", "human-check", "no-response") else 0
            if bad >= STOP_AFTER:
                print("stopped: several sign-ups in a row got no answer", flush=True)
                break
            time.sleep(4)
        for t, n, login, host, since in later:   # slow emails
            if verify(win, t, host, since, timeout=5):
                st, note = visit(win, t, login)
                rec(t, n, st, "verified late; " + note)
    osa(f'tell application "Google Chrome" to close window id {win}')
    return 0


if __name__ == "__main__":
    sys.exit(main())
