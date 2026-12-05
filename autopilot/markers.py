"""Exactly-once submission. A .submitting file without a .done file means the outcome is unknown:
that job is blocked until the candidate checks and runs Markers.clear(key).

Every marker is written twice when the URL has a canonical posting id (autopilot.ats.posting_id): once under the job
key and once under the posting id, so the same posting reached under another title or URL form is blocked too."""
import json
import os
import re
from datetime import datetime
from pathlib import Path

from autopilot.ats import posting_id

_KEY = re.compile(r"[A-Za-z0-9._-]+")
UNKNOWN = "earlier submit outcome unknown - verify manually then clear the marker"
DONE = "already submitted by autopilot"


class Markers:
    def __init__(self, directory: Path):
        self.dir = Path(directory)
        self.dir.mkdir(parents=True, exist_ok=True)

    def _p(self, key: str, ext: str) -> Path:
        if not _KEY.fullmatch(key) or key in (".", ".."):
            raise ValueError(f"invalid marker key {key!r}")
        path = self.dir / f"{key}.{ext}"
        if path.resolve().parent != self.dir.resolve():
            raise ValueError(f"marker key {key!r} escapes the marker directory")
        return path

    def _fsync_dir(self) -> None:
        fd = os.open(self.dir, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)

    def _create(self, path: Path, body: str) -> None:
        with open(path, "x") as f:
            f.write(body)
            f.flush()
            os.fsync(f.fileno())

    def _posting(self, key: str, url: str | None) -> str | None:
        """The posting id for url, else the one recorded in this key's .submitting marker."""
        pid = posting_id(url) if url else None
        if pid is None:
            try:
                pid = json.loads(self._p(key, "submitting").read_text()).get("posting_id")
            except (OSError, ValueError, AttributeError):
                pid = None
        if pid is not None and (not isinstance(pid, str) or not _KEY.fullmatch(pid) or pid == key):
            return None
        return pid

    def begin(self, key: str, url: str) -> None:
        """Exclusive: raises FileExistsError if this key (or this posting, under any key) already has a marker.
        Nothing is left behind when it raises."""
        pid = posting_id(url)
        if pid == key:
            pid = None
        key_path = self._p(key, "submitting")
        pid_path = self._p(pid, "submitting") if pid else None
        if pid and self._p(pid, "done").exists():
            raise FileExistsError(f"posting {pid} already submitted")
        body = json.dumps({"url": url, "posting_id": pid, "at": datetime.now().isoformat()})
        self._create(key_path, body)
        if pid_path is not None:
            try:
                self._create(pid_path, json.dumps({"url": url, "key": key, "at": datetime.now().isoformat()}))
            except BaseException:
                key_path.unlink(missing_ok=True)       # nothing was clicked: roll the key marker back
                self._fsync_dir()
                raise
        self._fsync_dir()

    def _done_one(self, key: str) -> None:
        final = self._p(key, "done")
        tmp = self._p(key, "done.tmp")
        with open(tmp, "w") as f:
            f.write(datetime.now().isoformat())
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, final)

    def done(self, key: str, url: str | None = None) -> None:
        pid = self._posting(key, url)
        self._done_one(key)
        if pid:
            self._done_one(pid)
        self._fsync_dir()

    def blocked(self, key: str, url: str | None = None) -> str | None:
        if self._p(key, "done").exists():
            return DONE
        if self._p(key, "submitting").exists():
            return UNKNOWN
        pid = posting_id(url) if url else None
        if pid and pid != key:
            if self._p(pid, "done").exists():
                return f"{DONE} (same posting {pid})"
            if self._p(pid, "submitting").exists():
                return f"{UNKNOWN} (same posting {pid})"
        return None

    def _linked(self, name: str) -> list:
        """The other marker name recorded in name's .submitting file (key -> posting id, posting id -> key)."""
        try:
            info = json.loads(self._p(name, "submitting").read_text())
        except (OSError, ValueError):
            return []
        other = [info.get(f) for f in ("posting_id", "key")] if isinstance(info, dict) else []
        return [o for o in other if isinstance(o, str) and _KEY.fullmatch(o) and o not in (".", "..", name)]

    def clear(self, key: str) -> None:
        """Remove this marker name's files and the linked key / posting-id markers (either name works)."""
        names = [key, *self._linked(key)]
        for name in names:
            for ext in ("submitting", "done"):
                self._p(name, ext).unlink(missing_ok=True)
