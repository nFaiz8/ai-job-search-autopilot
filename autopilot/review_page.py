"""The candidate's read-only page on review.faiz.pics: a mirror of this pipeline, where they can also answer form questions.

  python -m autopilot.review_page push   -> sends the tracker and the pending questions (only docs that changed)
  python -m autopilot.review_page pull   -> saves the answers he typed and the Workday accounts he made, and puts those
                                           jobs back in the queue
  python -m autopilot.review_page sync   -> pull, then push (the every-15-minutes LaunchAgent; the pull is skipped while
                                           a run holds autopilot/.lock, so the tracker has one writer at a time)

A question the answer stage cannot answer is queued in ask-state.json and pushed at once (push_now, called by
ask_user.ask), so it is on the page within seconds instead of after the run ends.

The pipeline still applies on its own; the page only shows what happened and collects answers to the questions
queued in ask-state.json "pending". An answer is saved like a texted reply (user-answers.json), its pending entry
dropped, and the tracker row gets chrome_queue.REQUEUED so a job a Chrome pass parked as "needs_you" is retried.

Config: autopilot/review-page.json {"url": "https://review.faiz.pics", "person": "<your id>"} (see
review-page.example.json). Secrets in the Keychain (account "review"): autopilot-review-sync-key-<person>, and the
shared Access service token autopilot-review-cf-id / autopilot-review-cf-secret. Without a Keychain item the
environment is read instead: AUTOPILOT_REVIEW_SYNC_KEY, AUTOPILOT_REVIEW_CF_ID, AUTOPILOT_REVIEW_CF_SECRET.
"""
from __future__ import annotations

import contextlib
import errno
import fcntl
import hashlib
import os
import json
import re
import sys
import urllib.error
import urllib.request
from datetime import date
from pathlib import Path

from autopilot import ask_user
from autopilot.ats import workday_tenant
from autopilot.chrome_queue import REQUEUED
from autopilot.ledger import Accounts, Tracker, _status
from autopilot.models import make_key
from autopilot.paths import APPLY_EMAIL, Settings

BASE = Path(__file__).resolve().parent
CONFIG = BASE / "review-page.json"
STATE = BASE / "review-page-state.json"
LOCK = BASE / ".review-lock"
DOC_ID = re.compile(r"[A-Za-z0-9_\-.~:@+]{1,200}")
CHUNK = 150
TIMEOUT = 60
SENT = {"applied", "interview", "offer"}
ACCOUNT_STOP = "account needed"
SKIP = ("user: skip", "skipped:", "; skipped", "veto", "already applied")


def key_of(company: str, role: str) -> str:
    k = re.sub(r"[^A-Za-z0-9_\-.~:@+]", "-", make_key(company, role))[:200]
    return k or "job"


def _pair(company, role) -> tuple:
    return str(company or "").strip().casefold(), str(role or "").strip().casefold()


def _note_after(notes: str, marker: str) -> str:
    tail = notes.rsplit(marker, 1)[1]
    return tail.split("; ")[0].strip(" -:") or marker.strip(":")


def _needs_you(notes: str) -> str | None:
    """The needs_you note still standing (none, if the job was requeued from the page after it)."""
    tail = notes.rsplit(REQUEUED, 1)[1] if REQUEUED in notes else notes
    return _note_after(tail, "needs_you:") if "needs_you:" in tail else None


def _account_stop(r: dict) -> str | None:
    """The Workday tenant whose sign-in page stopped this row, if that is what it is waiting on."""
    ny = _needs_you(r.get("notes", "") or "")
    return workday_tenant(r.get("source") or "") if ny and ny.startswith(ACCOUNT_STOP) else None


def _fit(v) -> int | None:
    m = re.search(r"\d+", str(v or ""))
    return int(m.group()) if m else None


def build_docs(rows: list, pending: dict, today: str) -> dict:
    """{(collection, doc_id): data} for every tracker row and every pending question."""
    asked = {}
    for p in pending.values():
        asked.setdefault(_pair(p.get("company"), p.get("role")), []).append(p)
    docs, seen = {}, set()

    def job(company, role, found, url, fit=None, deadline=""):
        key = key_of(company, role)
        docs[("jobs", key)] = {"company": company, "role": role, "found": found, "url": url, "fit": fit,
                               "deadline": deadline}
        t = workday_tenant(url) if url else None
        if t and DOC_ID.fullmatch(t + "-w") and ("workday", t + "-w") not in docs:
            docs[("workday", t + "-w")] = {"tenant": t, "company": company, "status": "active", "at": today}
        return key

    def account_card(t, r):
        card = docs.get(("workday", t + "-w"))
        if card is None or card["status"] == "active":
            card = docs[("workday", t + "-w")] = {"tenant": t, "company": r["company"], "status": "", "jobs": 0,
                                                  "roles": [], "url": r.get("source", ""), "email": APPLY_EMAIL,
                                                  "at": today}
        card["jobs"] += 1
        card["roles"].append(r["role"])

    def questions(key, url, qs):
        docs[("previews", key)] = {"key": key, "at": today, "preview": {
            "url": url, "fields": [], "unknown": [p["question"] for p in qs],
            "options": {p["question"]: list(p.get("options") or []) for p in qs if p.get("options")}}}

    for r in rows:
        notes, st, pair = r.get("notes", "") or "", _status(r.get("status")), _pair(r["company"], r["role"])
        url = r.get("source", "") or ""
        key = job(r["company"], r["role"], r.get("date", ""), url, _fit(r.get("fit_rating")), r.get("deadline", ""))
        seen.add(pair)
        skip = st not in SENT and any(m in notes for m in SKIP)
        docs[("decisions", key)] = {"decision": "skip" if skip else "pick", "note": "", "at": today}
        if st in SENT:
            docs[("status", key)] = {"status": "submitted", "date": r.get("date", "")}
        elif "posting closed" in notes:
            docs[("status", key)] = {"status": "closed", "date": r.get("date", "")}
        elif skip:
            pass
        elif pair in asked:
            questions(key, url, asked[pair])
        elif "VERIFY MANUALLY" in notes:
            docs[("status", key)] = {"status": "held", "note": "Check whether this one went through: "
                                     + _note_after(notes, "VERIFY MANUALLY")}
        elif _account_stop(r) and DOC_ID.fullmatch(_account_stop(r) + "-w"):
            account_card(_account_stop(r), r)       # the page shows the job as waiting on this account
        elif _needs_you(notes):
            docs[("status", key)] = {"status": "held", "note": _needs_you(notes)}
    for pair, qs in asked.items():
        if pair not in seen:
            key = job(qs[0].get("company", ""), qs[0].get("role", ""), today, "")
            docs[("decisions", key)] = {"decision": "pick", "note": "", "at": today}
            questions(key, "", qs)
    return docs


def _sha(data) -> str:
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


def diff(docs: dict, state: dict) -> tuple:
    """(writes, new_state): a set for each new or changed doc, a delete for each doc sent before and gone now."""
    new = {f"{c}/{d}": _sha(v) for (c, d), v in docs.items()}
    writes = [{"op": "set", "collection": c, "doc_id": d, "data": v} for (c, d), v in docs.items()
              if state.get(f"{c}/{d}") != new[f"{c}/{d}"]]
    writes += [{"op": "delete", "collection": k.split("/", 1)[0], "doc_id": k.split("/", 1)[1]}
               for k in state if k not in new]
    return writes, new


def apply_answers(answer_docs: dict, settings, base: Path, today: str) -> int:
    """Save each typed answer that matches a pending question; returns how many were saved."""
    state_path = Path(base) / "ask-state.json"
    pending = (json.loads(state_path.read_text(encoding="utf-8")) if state_path.is_file() else {}).get("pending") or {}
    saved = 0
    for key, doc in answer_docs.items():
        typed = {ask_user.normalize(x.get("q", "")): str(x.get("a", "")).strip()
                 for x in (doc or {}).get("answers") or [] if isinstance(x, dict)}
        for code, p in pending.items():
            if key_of(p.get("company", ""), p.get("role", "")) != key:
                continue
            a = typed.get(ask_user.normalize(p.get("question", "")))
            if not a:
                continue
            opts = list(p.get("options") or [])
            if opts:
                a = ask_user.pick_option(a, opts)
                if a is None:
                    continue
            ask_user.save_answer(p["question"], a, opts, p.get("company", ""), Path(base))
            ask_user._drop_pending(state_path, code)
            Tracker(settings.tracker).upsert({"company": p.get("company", ""), "role": p.get("role", ""),
                                              "notes": f"{REQUEUED} {today} (answers)"})
            saved += 1
    return saved


def apply_accounts(account_docs: dict, settings, today: str) -> int:
    """He made a Workday account in his Chrome and tapped I made it: mark the tenant active and requeue every job
    stopped at its sign-in page. Only tenants with such a job are touched. Returns how many tenants were applied."""
    rows = Tracker(settings.tracker).rows()
    stopped = {}
    for r in rows:
        t = _account_stop(r)
        if t:
            stopped.setdefault(t, []).append(r)
    done = 0
    for t, doc in account_docs.items():
        if not isinstance(doc, dict) or doc.get("made") is not True or t not in stopped:
            continue
        Accounts(settings.accounts).set(t, stopped[t][0].get("source", ""), "active")
        for r in stopped[t]:
            Tracker(settings.tracker).upsert({"company": r["company"], "role": r["role"],
                                              "notes": f"{REQUEUED} {today} (account)"})
        done += 1
    return done


ENV_SECRETS = {"autopilot-review-cf-id": "AUTOPILOT_REVIEW_CF_ID",
               "autopilot-review-cf-secret": "AUTOPILOT_REVIEW_CF_SECRET"}


def _secret(name: str) -> str:
    env = ENV_SECRETS.get(name) or ("AUTOPILOT_REVIEW_SYNC_KEY" if name.startswith("autopilot-review-sync-key-") else "")
    v = None
    try:
        import keyring
        v = keyring.get_password(name, "review")
    except Exception:              # no keyring backend (Linux without a Secret Service): fall back to the environment
        v = None
    v = v or os.environ.get(env, "")
    if not v:
        raise SystemExit(f"missing Keychain item {name} (account 'review') and ${env} is not set")
    return v


@contextlib.contextmanager
def _review_lock():
    """One push/pull at a time: push_now (mid-run) and the sync LaunchAgent both write review-page-state.json."""
    fd = os.open(LOCK, os.O_CREAT | os.O_RDWR, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


@contextlib.contextmanager
def _run_lock_if_free(settings):
    """True while holding autopilot/.lock (no run in progress), False if a run holds it."""
    fd = os.open(settings.lock, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o644)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as e:
            if e.errno in (errno.EWOULDBLOCK, errno.EAGAIN):
                yield False
                return
            raise
        yield True
    finally:
        os.close(fd)


def _request(method: str, path: str, body=None) -> dict:
    cfg = json.loads(CONFIG.read_text(encoding="utf-8"))
    if not str(cfg.get("url", "")).startswith("https://") or not DOC_ID.fullmatch(str(cfg.get("person", ""))):
        raise SystemExit("review-page.json needs an https url and a person id")
    req = urllib.request.Request(cfg["url"].rstrip("/") + f"/api/p/{cfg['person']}" + path, method=method,
                                 data=None if body is None else json.dumps(body).encode())
    req.add_header("User-Agent", "autopilot-review-sync/1.0")   # Cloudflare blocks Python-urllib (error 1010)
    req.add_header("CF-Access-Client-Id", _secret("autopilot-review-cf-id"))
    req.add_header("CF-Access-Client-Secret", _secret("autopilot-review-cf-secret"))
    req.add_header("X-Sync-Key", _secret(f"autopilot-review-sync-key-{cfg['person']}"))
    req.add_header("Accept", "application/json")
    if body is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            raw = r.read()
    except urllib.error.HTTPError as e:
        raise SystemExit(f"review server {method} {path}: HTTP {e.code}") from None
    try:
        return json.loads(raw)
    except ValueError:
        raise SystemExit(f"review server {method} {path}: not JSON (service token rejected?)") from None


def push(settings, today: str) -> int:
    st = json.loads((settings.autopilot / "ask-state.json").read_text(encoding="utf-8")) \
        if (settings.autopilot / "ask-state.json").is_file() else {}
    docs = build_docs(Tracker(settings.tracker).rows(), st.get("pending") or {}, today)
    old = json.loads(STATE.read_text(encoding="utf-8")) if STATE.is_file() else {}
    writes, new = diff(docs, old)
    for i in range(0, len(writes), CHUNK):
        _request("POST", "/batch", {"writes": writes[i:i + CHUNK]})
        # Record progress per chunk: a failure later never resends (or forgets) what already went through.
        done = writes[:i + CHUNK]
        part = dict(old)
        for w in done:
            k = f"{w['collection']}/{w['doc_id']}"
            if w["op"] == "set":
                part[k] = new[k]
            else:
                part.pop(k, None)
        STATE.write_text(json.dumps(part), encoding="utf-8")
    return len(writes)


def _docs(coll: str) -> dict:
    return {d["id"]: d["data"] for d in _request("GET", f"/c/{coll}").get("docs", [])
            if isinstance(d, dict) and isinstance(d.get("data"), dict)}


def pull(settings, today: str) -> int:
    return apply_answers(_docs("answers"), settings, settings.autopilot, today) + \
        apply_accounts(_docs("accounts"), settings, today)


def sync(settings, today: str) -> int:
    """Pull (only when no run is in progress, so the tracker has one writer), then push."""
    got = 0
    with _run_lock_if_free(settings) as free:
        if free:
            got = pull(settings, today)
    return got + push(settings, today)


def push_now(base) -> bool:
    """Best-effort push right after a question is queued. Never raises: the end-of-run push is the fallback."""
    try:
        if Path(base).resolve() != BASE or not CONFIG.is_file() or os.environ.get("AUTOPILOT_ASK_PUSH", "1") == "0":
            return False
        with _review_lock():
            push(Settings.for_root(BASE.parent), date.today().isoformat())
        return True
    except (Exception, SystemExit) as e:          # network down, token rejected, missing secret
        print(f"review page push_now failed: {e}", file=sys.stderr)
        return False


COMMANDS = {"push": push, "pull": pull, "sync": sync}


def main(argv: list) -> int:
    if len(argv) != 1 or argv[0] not in COMMANDS:
        print(__doc__, file=sys.stderr)
        return 2
    if not CONFIG.is_file():
        return 0
    settings = Settings.for_root(BASE.parent)
    today = date.today().isoformat()
    with _review_lock():
        print(COMMANDS[argv[0]](settings, today))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
