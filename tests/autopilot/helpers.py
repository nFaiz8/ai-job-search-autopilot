import importlib.util
import json
import unittest
from pathlib import Path

from autopilot.paths import Settings

HAS_PLAYWRIGHT = importlib.util.find_spec("playwright") is not None
requires_playwright = unittest.skipUnless(HAS_PLAYWRIGHT, "playwright not installed (use autopilot/.venv/bin/python)")
FIXTURES = Path(__file__).resolve().parent / "fixtures"

TRACKER_HEADER = ("date,company,sector,role,role_type,channel,status,contact_person,"
                  "fit_rating,notes,cv_file,cover_letter_file,source,deadline\n")


def make_root(tmp: Path, tracker_rows: str = "", deny: list | None = None) -> Settings:
    """Build a throwaway repo layout and return Settings pointing at it."""
    s = Settings.for_root(tmp)
    s.tracker.write_text(TRACKER_HEADER + tracker_rows, encoding="utf-8")
    s.deny_simplify.parent.mkdir(parents=True, exist_ok=True)
    s.deny_simplify.write_text(json.dumps({"companies": deny or []}), encoding="utf-8")
    s.eval_framework.parent.mkdir(parents=True, exist_ok=True)
    s.eval_framework.write_text(
        "| Company is a defense contractor ... e.g. Anduril, Shield AI, Lockheed Martin, "
        "Northrop Grumman, RTX (Raytheon), General Dynamics, L3Harris, BAE Systems, Saronic, and similar |\n",
        encoding="utf-8")
    s.autopilot.mkdir(parents=True, exist_ok=True)
    return s


def alive(pid: int) -> bool:
    """True while process pid exists."""
    import os
    import subprocess
    import sys
    if sys.platform == "win32":
        out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True, text=True).stdout
        return str(pid) in out.split()
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True
