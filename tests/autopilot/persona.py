"""The fake candidate every autopilot test runs as. No test reads the real autopilot/profile.json."""
import json
import os
import tempfile
from pathlib import Path

NAME = "Alex Rivera"
EMAIL = "alex.rivera@example.com"
PHONE_PLAIN = "5550100123"
PHONE_E164 = "+15550100123"
PHONE_FMT = "(555) 010-0123"
LOCATION = "Springfield, NJ"
CURRENT_SCHOOL = "Example Community College"
FORMER_SCHOOL = "State University"
FORMER_SCHOOL_ALIAS = "State University - Main Campus"
NOT_YET_ADMITTED = "Example Institute of Technology"
EMPLOYER = "Acme Devices"
GPA_ANSWER = "Below 2.5"
GPA_NOTE = "GPA available on request."
RESUME_NAME = f"{NAME} Resume.pdf"
COVER_NAME = f"{NAME} Cover Letter.pdf"

CANDIDATE = {
    "name": NAME, "email": EMAIL, "phone": PHONE_E164, "current_school": CURRENT_SCHOOL,
    "school_aliases": [[CURRENT_SCHOOL, None], [FORMER_SCHOOL_ALIAS, None], [FORMER_SCHOOL, None]],
    "gpa": {"answer": GPA_ANSWER, "max": 2.5, "note": GPA_NOTE},
    "not_yet_admitted": [NOT_YET_ADMITTED],
    "eeo": {"race": "White"},
}


def install() -> Path:
    """Write the persona as a profile.json in a temp dir and point AUTOPILOT_PROFILE at it (before autopilot imports)."""
    path = Path(tempfile.mkdtemp(prefix="autopilot-persona-")) / "profile.json"
    path.write_text(json.dumps({"candidate": CANDIDATE}), encoding="utf-8")
    os.environ["AUTOPILOT_PROFILE"] = str(path)
    return path
