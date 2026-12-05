"""Text the candidate a form question the answer stage could not answer, and wait for the reply.

Replies are read from the Messages database (read-only). A reply is a text starting with the question's code
("Q7 yes"). Answers are saved in user-answers.json so the same question is never asked twice; a reply that arrives
after the timeout is picked up by collect_late_replies() at the start of the next run.
"""
import argparse
import json
import os
import re
import sqlite3
import subprocess
import sys
import threading
import time
from datetime import date
from pathlib import Path

BASE = Path(__file__).resolve().parent
CHAT_DB = Path.home() / "Library/Messages/chat.db"
APPLE_EPOCH = 978307200          # 2001-01-01 in unix seconds; message.date is nanoseconds since then
MSG_MAX = 600
POLL_S = 10
NUDGE = "didn't match an option, reply one of:"
_LOCK = threading.Lock()


def normalize(q: str) -> str:
    q = re.sub(r"[^\w\s]", " ", str(q).lower())
    return re.sub(r"\s+", " ", q).strip()


def _load(path: Path) -> dict:
    try:
        d = json.loads(path.read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _save(path: Path, data: dict) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=1, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


def pick_option(reply: str, options: list) -> str | None:
    """Exact (case-insensitive), else unique prefix, else unique substring, else a single-letter A/B/C index."""
    r = re.sub(r"\s+", " ", reply).strip().strip("\"'").casefold()
    if not r:
        return None
    low = [o.casefold() for o in options]
    for o, lo in zip(options, low):
        if lo == r:
            return o
    for test in (lambda lo: lo.startswith(r), lambda lo: r in lo):
        hits = [o for o, lo in zip(options, low) if test(lo)]
        if len(hits) == 1:
            return hits[0]
    m = re.fullmatch(r"([a-z])[).:]?", r)
    if m and ord(m.group(1)) - 97 < len(options):
        return options[ord(m.group(1)) - 97]
    return None


def lookup(question: str, options, base: Path = BASE) -> str | None:
    saved = _load(base / "user-answers.json").get(normalize(question))
    ans = saved.get("answer") if isinstance(saved, dict) else None
    if not isinstance(ans, str) or not ans.strip():
        return None
    if not options:
        return ans
    return pick_option(ans, options) if ans.casefold() in {o.casefold() for o in options} else None


def save_answer(question: str, answer: str, options, company: str, base: Path = BASE) -> None:
    with _LOCK:
        path = base / "user-answers.json"
        data = _load(path)
        data[normalize(question)] = {"answer": answer, "options_seen": list(options or []),
                                     "date": date.today().isoformat(), "company": company}
        _save(path, data)


def decode_attributed(blob) -> str | None:
    """The NSString payload of a typedstream attributedBody blob (message.text is NULL on recent macOS)."""
    if not blob:
        return None
    blob = bytes(blob)
    i = blob.find(b"NSString")
    if i < 0:
        return None
    j = blob.find(b"+", i + 8, i + 24)
    if j < 0 or j + 1 >= len(blob):
        return None
    n, pos = blob[j + 1], j + 2
    if n == 0x81:
        n, pos = int.from_bytes(blob[pos:pos + 2], "little"), pos + 2
    elif n == 0x82:
        n, pos = int.from_bytes(blob[pos:pos + 4], "little"), pos + 4
    elif n == 0x83:
        n, pos = int.from_bytes(blob[pos:pos + 8], "little"), pos + 8
    raw = blob[pos:pos + n]
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("utf-8", "ignore") or None


def _recent_texts(db: Path, since_ns: int, limit: int) -> list:
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=5)
    try:
        rows = con.execute("SELECT text, attributedBody FROM message WHERE date > ? ORDER BY ROWID DESC LIMIT ?",
                           (since_ns, limit)).fetchall()
    finally:
        con.close()
    out = []
    for text, blob in rows:
        t = text if text else decode_attributed(blob)
        if t:
            out.append(t.strip())
    return out


def _reply_to(code: str, texts: list, skip: set):
    """The remainder of the newest text that starts with `code`, ignoring our own outgoing messages."""
    pat = re.compile(rf"^{re.escape(code)}(?![\w])[\s:,\-.]*(.*)$", re.I | re.S)
    for t in texts:
        if t in skip or NUDGE in t or f'Reply "{code} ' in t:
            continue
        m = pat.match(t)
        if m and m.group(1).strip():
            return m.group(1).strip()
    return None


def _now_ns() -> int:
    return int((time.time() - APPLE_EPOCH) * 1e9)


def _ns(epoch: float) -> int:
    return int((epoch - APPLE_EPOCH - 1) * 1e9)


SHOW_OPTIONS_MAX = 8      # list at most this many choices in a text; longer lists are described, never dumped


def build_message(code, company, role, question, options) -> str:
    """Question first, reply instructions always intact; options only when the list is short enough to read."""
    tail = f' Reply "{code} <answer>"'
    if options and len(options) <= SHOW_OPTIONS_MAX:
        opts = f" Options: {' / '.join(options)}"
    elif options:
        opts = f" ({len(options)} choices - reply with the exact choice text)"
    else:
        opts = ""
    if len(f'{code} {company} - {role}: ""') + len(opts) + len(tail) + 20 > MSG_MAX:
        opts = f" ({len(options)} choices)" if options else ""
    head = f'{code} {company} - {role}: "'
    room = MSG_MAX - len(head) - len('"') - len(opts) - len(tail)
    q = question if len(question) <= room else question[:max(room - 3, 0)] + "..."
    return f'{head}{q}"{opts}{tail}'[:MSG_MAX]


def _send_text(msg: str, base: Path = BASE) -> bool:
    try:
        return subprocess.run([str(base / "text_me.sh"), msg], capture_output=True, timeout=60).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def _next_code(state_path: Path, question, options, company, role) -> str:
    with _LOCK:
        st = _load(state_path)
        n = int(st.get("counter", 0)) + 1
        code = f"Q{n}"
        st["counter"] = n
        st.setdefault("pending", {})[code] = {"question": question, "options": list(options or []),
                                              "company": company, "role": role, "asked_at": time.time()}
        _save(state_path, st)
    return code


def pending_code(question: str, base=BASE) -> str | None:
    key = normalize(question)
    for code, p in (_load(Path(base) / "ask-state.json").get("pending") or {}).items():
        if normalize(p.get("question", "")) == key:
            return code
    return None


def _drop_pending(state_path: Path, code: str) -> None:
    with _LOCK:
        st = _load(state_path)
        st.get("pending", {}).pop(code, None)
        _save(state_path, st)


def _post_to_page(base: Path) -> None:
    """Put the newly queued question on the review page now (only when review-page.json is set up)."""
    from autopilot import review_page        # lazy: review_page imports this module
    review_page.push_now(base)


def ask(question: str, options: list | None, company: str, role: str, timeout_s: float = 900, *, base=BASE,
        db=CHAT_DB, dry_run: bool = False, send=None, poll_s: float = POLL_S, sleep=time.sleep):
    """The candidate's answer, or None (disabled, paused, dry run without a saved answer, send failure, timeout)."""
    base = Path(base)
    if os.environ.get("AUTOPILOT_ASK", "1") == "0":
        return None
    saved = lookup(question, options, base)
    if saved is not None:
        return saved
    if dry_run or (base / "PAUSE").exists():
        return None
    if os.environ.get("AUTOPILOT_ASK_MODE", "queue") != "text":
        # Default since 2026-11-17: texts to the candidate's own number land silently in "note to self", and a
        # blocking wait stalls the whole run. Queue the question instead (ask-state.json "pending"); the job parks,
        # and once the answer is saved in user-answers.json the retried job uses it. AUTOPILOT_ASK_MODE=text
        # restores text-and-wait.
        if pending_code(question, base) is None:
            _next_code(base / "ask-state.json", question, options, company, role)
            _post_to_page(base)
        return None
    send = send or (lambda m: _send_text(m, base))
    state = base / "ask-state.json"
    code = _next_code(state, question, options, company, role)
    asked_at = time.time()
    msg = build_message(code, company, role, question, options)
    sent = {msg}
    if not send(msg):
        return None
    deadline = time.monotonic() + timeout_s
    nudged = False
    while True:
        try:
            reply = _reply_to(code, _recent_texts(Path(db), _ns(asked_at), 50), sent)
        except (sqlite3.Error, OSError):
            reply = None
        if reply is not None:
            answer = reply
            if options:
                answer = pick_option(reply, options)
                if answer is None and not nudged:
                    nudged = True
                    shown = options if len(options) <= SHOW_OPTIONS_MAX else options[:SHOW_OPTIONS_MAX] + ["..."]
                    nudge = f"{code}: {NUDGE} {' / '.join(shown)}"[:MSG_MAX]
                    sent.add(nudge)
                    send(nudge)
            if answer is not None:
                save_answer(question, answer, options, company, base)
                _drop_pending(state, code)
                return answer
        if time.monotonic() >= deadline:
            return None
        sleep(min(poll_s, max(deadline - time.monotonic(), 0)))


def collect_late_replies(*, base=BASE, db=CHAT_DB) -> int:
    """Save replies to questions still pending (e.g. answered after the timeout). Returns how many were saved."""
    base = Path(base)
    state = base / "ask-state.json"
    pending = _load(state).get("pending") or {}
    got = 0
    for code, p in list(pending.items()):
        try:
            texts = _recent_texts(Path(db), _ns(float(p.get("asked_at", 0))), 400)
        except (sqlite3.Error, OSError):
            return got
        reply = _reply_to(code, texts, set())
        if reply is None:
            continue
        opts = p.get("options") or []
        answer = pick_option(reply, opts) if opts else reply
        if answer is None:
            continue
        save_answer(p["question"], answer, opts, p.get("company", ""), base)
        _drop_pending(state, code)
        got += 1
    return got


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="autopilot.ask_user")
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("ask")
    a.add_argument("--company", required=True)
    a.add_argument("--role", required=True)
    a.add_argument("--question", required=True)
    a.add_argument("--option", action="append", default=[])
    a.add_argument("--timeout", type=float, default=900)
    args = ap.parse_args(argv)
    ans = ask(args.question, args.option or None, args.company, args.role, args.timeout)
    if ans is None:
        return 2
    print(ans)
    return 0


if __name__ == "__main__":
    sys.exit(main())
