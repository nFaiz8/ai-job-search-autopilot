"""Plain data passed between stages. Everything round-trips through JSON files in runs/<date>/."""
import sys
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
from job_key import make_key  # noqa: E402


class _Json:
    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict):
        names = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in d.items() if k in names})


@dataclass
class Candidate(_Json):
    company: str
    title: str
    location: str
    url: str            # canonical apply/posting URL
    source: str         # "simplify" | "ats-boards" | "sweep" | "workday" | "usajobs"
    source_id: str      # id usable with that CLI's `detail`
    date: str | None = None

    @property
    def key(self) -> str:
        return make_key(self.company, self.title, self.url)


def _s(value, limit: int) -> str:
    """Untrusted model output -> a clipped plain string ('' for None)."""
    return "" if value is None else " ".join(str(value).split())[:limit]


WORK_MODES = ("onsite", "hybrid", "remote")


@dataclass
class Evaluation(_Json):
    key: str
    score: int
    veto: str                     # "pass" | "fail" | "flag"
    veto_reason: str = ""
    eligible: bool = True
    ineligible_reason: str = ""
    gpa_flag: bool = False
    deadline: str | None = None
    sector: str = ""
    role_type: str = "internship"
    summary: str = ""
    caps_found: list = field(default_factory=list)   # [{"max": int, "window_days": int|None, "scope": "company"|"role", "quote": str}]
    # Search-only extras (found.py); all optional, so an older evaluation.json without them still loads.
    location: str = ""            # as posted
    salary: str = ""              # posted pay, "" when not posted
    work_mode: str = ""           # "onsite" | "hybrid" | "remote" | ""
    requirements: list = field(default_factory=list)   # up to 5 short strings: what the employer expects

    @classmethod
    def from_dict(cls, d: dict):
        """Tolerates the search-only keys being absent and sanitizes them (model output)."""
        ev = super().from_dict(d)
        ev.location = _s(ev.location, 120)
        ev.salary = _s(ev.salary, 80)
        mode = _s(ev.work_mode, 20).lower()
        ev.work_mode = mode if mode in WORK_MODES else ""
        reqs = ev.requirements if isinstance(ev.requirements, (list, tuple)) else []
        ev.requirements = [t for t in (_s(r, 100) for r in reqs if isinstance(r, (str, int, float))) if t][:5]
        return ev


@dataclass
class Field(_Json):
    key: str
    label: str
    kind: str          # text|textarea|email|tel|url|number|date|file|select|combobox|radio|checkbox|multiselect|boolean|yesno
    required: bool
    selector: str
    options: list = field(default_factory=list)
    max_length: int | None = None
    multiple: bool = False   # a combobox that takes several options (answer is a list)
    searchable: bool = False  # a search-as-you-type select: the dump holds only its first page, so options is left empty


@dataclass
class FormPage(_Json):
    url: str
    ats: str
    index: int
    fields: list = field(default_factory=list)
    final: bool = True

    @classmethod
    def from_dict(cls, d: dict) -> "FormPage":
        d = dict(d)
        d["fields"] = [f if isinstance(f, Field) else Field.from_dict(f) for f in d.get("fields", [])]
        names = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in d.items() if k in names})


@dataclass
class Answers(_Json):
    values: dict = field(default_factory=dict)   # field key -> str | list[str] | bool | "@cv" | "@cover"
    unknown: list = field(default_factory=list)  # field keys Claude could not answer truthfully


@dataclass
class SubmitResult(_Json):
    status: str            # "applied" | "parked" | "verify_manually" | "dry_run" | "needs_account" | "skipped"
    reason: str = ""
    screenshots: list = field(default_factory=list)
