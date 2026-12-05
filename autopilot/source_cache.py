"""Persistent per-posting detail cache for sources with no detail endpoint (USAJobs).

The search response is the only place the text exists, so scrape() stores it here (keyed by source_id) and
fetch_detail() reads it back during evaluation. Entries carry a "cached" ISO date; entries older than MAX_AGE_DAYS
are dropped on save. Writes are atomic (temp file + os.replace)."""
import json
import logging
import os
import tempfile
from datetime import date, timedelta
from pathlib import Path

log = logging.getLogger(__name__)
MAX_AGE_DAYS = 30


class SourceCache:
    def __init__(self, path, today: "date | None" = None):
        self.path = Path(path)
        self.today = today or date.today()
        self.data: dict = {}
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                self.data = {k: v for k, v in raw.items() if isinstance(v, dict)}
        except FileNotFoundError:
            pass
        except (OSError, ValueError) as e:
            log.warning("source cache unreadable (%s): starting empty", type(e).__name__)

    def get(self, source_id: str) -> "dict | None":
        return self.data.get(source_id)

    def put(self, source_id: str, entry: dict) -> None:
        self.data[source_id] = {**entry, "cached": self.today.isoformat()}

    def prune(self) -> int:
        cutoff = (self.today - timedelta(days=MAX_AGE_DAYS)).isoformat()
        old = [k for k, v in self.data.items() if str(v.get("cached", "")) < cutoff]
        for k in old:
            del self.data[k]
        return len(old)

    def save(self) -> None:
        self.prune()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self.path.parent, prefix=".source-cache-", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(self.data, f, ensure_ascii=False)
            os.replace(tmp, self.path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
