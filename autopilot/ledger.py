"""State the autopilot reads and writes: tracker CSV, seen.json, accounts.csv."""
import csv
import io
import json
import os
import re
from datetime import date as _date
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from autopilot.ats import posting_id
from autopilot.models import make_key

HEADER = ["date", "company", "sector", "role", "role_type", "channel", "status", "contact_person",
          "fit_rating", "notes", "cv_file", "cover_letter_file", "source", "deadline"]
FINAL = {"hired", "rejected", "no_response", "no response", "offer_declined", "offer declined", "withdrawn"}
ORDER = ["drafted", "applied", "interview", "offer"]
KEEP_QUERY = {"gh_jid", "jobId", "jobid", "id"}
SUFFIXES = {"inc", "corp", "corporation", "co", "llc", "ltd", "usa", "us", "company", "group", "holdings",
            "technologies", "technology", "industries", "plc", "the"}


def norm_company(name: str) -> str:
    """'RTX Corporation' -> 'rtx', 'Base Power Company' -> 'base power'."""
    words = re.sub(r"[^a-z0-9 ]+", " ", (name or "").lower()).split()
    while words and words[-1] in SUFFIXES:
        words.pop()
    while words and words[0] == "the":
        words.pop(0)
    return " ".join(words)


def sanitize_note(text: str) -> str:
    text = str(text or "").replace("\r", " ").replace("\n", " ").replace('"', "").replace(",", " -")
    return re.sub(r"\s+", " ", text).strip()


def archive_slug(company: str, role: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", f"{company} {role}".lower()).strip("_")


def norm_url(url: str) -> str:
    p = urlsplit((url or "").strip())
    q = urlencode([(k, v) for k, v in parse_qsl(p.query) if k in KEEP_QUERY])
    path = p.path.rstrip("/")
    return urlunsplit((p.scheme.lower(), (p.hostname or "").lower(), path, q, ""))


def _line(values: list) -> str:
    buf = io.StringIO()
    csv.writer(buf, lineterminator="\n").writerow(values)
    return buf.getvalue()


def _split_lines(text: str) -> list:
    """Split on "\\n" only, keeping each terminator. str.splitlines also breaks on \\x0b, \\x0c, \\x85, U+2028."""
    parts = text.split("\n")
    lines = [p + "\n" for p in parts[:-1]]
    if parts[-1]:
        lines.append(parts[-1])
    return lines


def _terminator(line: str) -> str:
    if line.endswith("\r\n"):
        return "\r\n"
    return "\n" if line.endswith("\n") else ""


def _parse(line: str) -> list:
    line = line[:-len(_terminator(line))] if _terminator(line) else line
    return next(csv.reader([line]), [])


def _status(value: str) -> str:
    return (value or "").strip().casefold()


# A later run that only finds the unknown-outcome marker repeats the flag; that is not a new click.
_VERIFY = re.compile(r"autopilot (\d{4}-\d{2}-\d{2}) VERIFY MANUALLY(?! - earlier submit outcome unknown)")


def _verify_dates(row: dict) -> list:
    """Click dates of the autopilot VERIFY MANUALLY notes on this row; the row date if a note carries none."""
    notes = row.get("notes", "") or ""
    if "VERIFY MANUALLY" not in notes or "autopilot" not in notes:
        return []
    return _VERIFY.findall(notes) or [row.get("date", "")]


class Tracker:
    def __init__(self, path: Path):
        self.path = Path(path)

    def _lines(self) -> list:
        # Bytes in, bytes out: no newline translation, so untouched lines keep their own endings.
        return _split_lines(self.path.read_bytes().decode("utf-8"))

    def rows(self) -> list:
        lines = self._lines()
        header = _parse(lines[0])
        return [dict(zip(header, _parse(l) + [""] * (len(header) - len(_parse(l)))))
                for l in lines[1:] if l.strip()]

    def keys(self) -> set:
        return {make_key(r["company"], r["role"]) for r in self.rows()}

    def sources(self) -> set:
        return {norm_url(r["source"]) for r in self.rows() if r.get("source")}

    def posting_ids(self) -> set:
        """Canonical posting ids of every row's source URL (any URL form of the same posting maps to one id)."""
        return {pid for r in self.rows() if r.get("source") for pid in [posting_id(r["source"])] if pid}

    def submitted_dates(self, company: str) -> list:
        """One date per row that is (or may be) a submitted application: any status past drafted, or an autopilot
        "VERIFY MANUALLY" row (an ambiguous click, most of them real submissions), dated by its click."""
        c = norm_company(company)
        out = []
        for r in self.rows():
            if norm_company(r["company"]) != c:
                continue
            if _status(r["status"]) not in ("drafted", ""):
                out.append(r["date"])
            else:
                clicks = _verify_dates(r)
                if clicks:
                    out.append(min(clicks))
        return out

    def autopilot_count(self, day: str) -> int:
        """Autopilot submissions on day, counting ambiguous (VERIFY MANUALLY) clicks made that day."""
        return sum(1 for r in self.rows() if "autopilot" in r.get("notes", "")
                   and ((r["date"] == day and _status(r["status"]) != "drafted") or day in _verify_dates(r)))

    def upsert(self, row: dict) -> str:
        lines = self._lines()
        header = _parse(lines[0])
        if not lines[-1].endswith("\n"):
            lines[-1] += "\n"
        if "notes" in row:
            row = {**row, "notes": sanitize_note(row["notes"])}
        c, r = row["company"].strip().casefold(), row["role"].strip().casefold()
        for i in range(len(lines) - 1, 0, -1):
            vals = _parse(lines[i])
            cur = dict(zip(header, vals + [""] * (len(header) - len(vals))))
            if cur["company"].strip().casefold() != c or cur["role"].strip().casefold() != r:
                continue
            cur_status = _status(cur["status"])
            if cur_status in FINAL:
                break
            new_status = _status(row.get("status") or cur["status"])
            if new_status == "drafted" and cur_status not in ORDER:
                return "unchanged"   # an unknown open status is never moved back to drafted
            if new_status in ORDER and cur_status in ORDER and ORDER.index(new_status) <= ORDER.index(cur_status):
                if new_status != cur_status or not row.get("notes"):
                    return "unchanged"
            merged = dict(cur)
            for k, v in row.items():
                if k == "notes":
                    if v and v not in cur["notes"]:
                        merged["notes"] = f"{cur['notes']}; {v}" if cur["notes"] else v
                elif k in ("company", "role", "date") or v in ("", None):
                    continue
                else:
                    merged[k] = v
            if cur_status == "drafted" and new_status != "drafted":
                merged["date"] = row.get("date") or _date.today().isoformat()
            if merged == cur:
                return "unchanged"
            term = _terminator(lines[i]) or "\n"
            lines[i] = _line([merged.get(h, "") for h in header])[:-1] + term
            self._write(lines)
            return "updated"
        full = {"date": _date.today().isoformat(), **row}
        lines.append(_line([full.get(h, "") for h in header]))
        self._write(lines)
        return "appended"

    def _write(self, lines: list) -> None:
        tmp = self.path.with_suffix(".tmp")
        tmp.write_bytes("".join(lines).encode("utf-8"))
        os.replace(tmp, self.path)


class Seen:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.data = json.loads(self.path.read_text()) if self.path.exists() else {}

    def has(self, key: str) -> bool:
        return key in self.data

    def retryable(self, key: str) -> bool:
        """An errored job is retried on later runs, up to 3 attempts in total."""
        info = self.data.get(key, {})
        return info.get("outcome") == "error" and info.get("attempts", 0) < 3

    def add(self, key: str, **info) -> None:
        self.data[key] = info

    def save(self) -> None:
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, indent=1, sort_keys=True))
        os.replace(tmp, self.path)


class Accounts:
    FIELDS = ["tenant", "url", "created", "status"]

    def __init__(self, path: Path):
        self.path = Path(path)

    def _all(self) -> list:
        if not self.path.exists():
            return []
        with self.path.open(newline="") as f:
            return list(csv.DictReader(f))

    def get(self, tenant: str) -> dict | None:
        return next((r for r in self._all() if r["tenant"] == tenant), None)

    def set(self, tenant: str, url: str, status: str) -> None:
        rows = [r for r in self._all() if r["tenant"] != tenant]
        old = self.get(tenant)
        rows.append({"tenant": tenant, "url": url, "status": status,
                     "created": old["created"] if old else _date.today().isoformat()})
        tmp = self.path.with_name(self.path.name + ".tmp")
        try:
            with tmp.open("w", newline="") as f:      # a crash mid-write never truncates accounts.csv
                w = csv.DictWriter(f, fieldnames=self.FIELDS, lineterminator="\n")
                w.writeheader()
                w.writerows(rows)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, self.path)
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise
