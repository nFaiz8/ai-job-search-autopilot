"""The candidate's own facts (name, email, phone, schools, GPA rule), read from the gitignored autopilot/profile.json.

Nothing personal lives in code: every rule that needs a fact reads it here, and a missing key means "no such rule".
profile.example.json documents each key. AUTOPILOT_PROFILE overrides the file's location (tests point it at a fake
persona). The file is read on every call (it is small), so a change takes effect without a restart.
"""
import json
import os
from pathlib import Path

DEFAULT_PATH = Path(__file__).resolve().parent / "profile.json"


def profile_path() -> Path:
    env = os.environ.get("AUTOPILOT_PROFILE", "").strip()
    return Path(env) if env else DEFAULT_PATH


def get(path=None) -> dict:
    """The profile's "candidate" object; {} when the file or the object is absent or unreadable."""
    try:
        data = json.loads(Path(path or profile_path()).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    cand = data.get("candidate") if isinstance(data, dict) else None
    return cand if isinstance(cand, dict) else {}


def apply_email() -> str:
    """candidate.email, else $AUTOPILOT_APPLY_EMAIL, else "" (the address every application is made from)."""
    email = get().get("email")
    if isinstance(email, str) and email.strip():
        return email.strip()
    return os.environ.get("AUTOPILOT_APPLY_EMAIL", "").strip()


def submit_names() -> dict:
    """File names the PDFs get in submit/<slug>/: "<name> Resume.pdf" (plain "Resume.pdf" without a name)."""
    name = get().get("name")
    prefix = f"{name.strip()} " if isinstance(name, str) and name.strip() else ""
    return {"cv_pdf": f"{prefix}Resume.pdf", "cover_pdf": f"{prefix}Cover Letter.pdf"}


def race() -> str:
    """candidate.eeo.race (e.g. "Asian"), lowercased; "" when unset (the self-ID race question is then left alone)."""
    eeo = get().get("eeo")
    r = eeo.get("race") if isinstance(eeo, dict) else None
    return r.strip().casefold() if isinstance(r, str) else ""
