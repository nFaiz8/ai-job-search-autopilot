"""Where a scored job goes next (spec section 2.2)."""
import os
from enum import Enum

from autopilot.paths import AUTO_ATS, CHROME_ATS, FIT_THRESHOLD


class Route(str, Enum):
    DROP = "drop"
    BELOW = "below_threshold"
    PARK = "park"
    AUTO = "auto"
    NEEDS_ACCOUNT = "needs_account"


def route(ev, ats: str) -> tuple:
    if ev.veto == "fail":
        return Route.DROP, f"veto: {ev.veto_reason}"
    if not ev.eligible:
        return Route.DROP, f"ineligible: {ev.ineligible_reason}"
    if ev.score < FIT_THRESHOLD:
        return Route.BELOW, f"fit {ev.score}"
    if ev.veto == "flag":
        return Route.PARK, f"veto flag (you decide): {ev.veto_reason}"
    a = ats.strip().lower()
    # AUTOPILOT_CHROME_ATS (comma list, set by run_daily.sh) sends more ATSes to the real-Chrome stage. Greenhouse
    # since 2026-11-17: after a run of automated submits it answered nearly every one with an emailed security-code
    # check (25 code emails, no receipts), while the same jobs went through from real Chrome with no code.
    extra = {x.strip().lower() for x in os.environ.get("AUTOPILOT_CHROME_ATS", "").split(",") if x.strip()}
    if a in extra:
        return Route.NEEDS_ACCOUNT, f"ATS {ats} goes to the Chrome stage (automated browser triggers its bot checks)"
    if a in AUTO_ATS:
        return Route.AUTO, ""
    if ats.strip().lower() in CHROME_ATS:
        return Route.NEEDS_ACCOUNT, f"ATS {ats} goes to the Chrome stage (automated browser triggers its bot checks)"
    return Route.NEEDS_ACCOUNT, f"ATS {ats} needs an account"
