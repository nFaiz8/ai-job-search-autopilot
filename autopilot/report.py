"""The candidate's view of a run: one notification and one markdown digest."""
import os
import re
import subprocess
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from urllib.parse import urlsplit

from autopilot import compat, paths


@dataclass
class Outcome:
    company: str
    title: str
    url: str
    status: str
    score: int | None = None
    reason: str = ""
    folder: str = ""
    ats: str = ""


SECTIONS = [
    ("found", "Found (search-only mode: scored and recorded in found.json, nothing drafted or submitted)"),
    ("verify_manually", "Verify manually (submit outcome unknown - check your email / the portal, then clear the marker)"),
    ("applied", "Submitted"),
    ("parked", "Parked - needs you"),
    ("needs_account", "Needs account - drafted, apply by hand"),
    ("error", "Errors (will retry tomorrow)"),
    ("deferred", "Deferred to tomorrow (cap reached)"),
    ("dry_run", "Dry run - filled but not submitted"),
    ("closed", "Closed postings skipped (the ATS says they are no longer open)"),
]

_NEWLINES = re.compile(r"\r\n|\r|\n")
_MD_META = str.maketrans({c: "\\" + c for c in "\\|[]<>`"})


def _text(value) -> str:
    """Make untrusted text safe for a markdown line: no line breaks, no table or markup metacharacters."""
    flat = _NEWLINES.sub(" ", str(value))
    return flat.translate(_MD_META)


def _https_url(url: str) -> str | None:
    """Return the URL percent-encoded for a markdown link target, or None unless it is https with a host."""
    try:
        parts = urlsplit(url or "")
    except ValueError:
        return None
    if parts.scheme != "https" or not parts.netloc:
        return None
    if any(ch.isspace() or ch in "<>[]\\`" for ch in url):
        return None
    return url.replace("(", "%28").replace(")", "%29")


def summary_line(outcomes) -> str:
    n = lambda s: sum(1 for o in outcomes if o.status == s)  # noqa: E731
    if paths.SEARCH_ONLY:
        return (f"Found {n('found')} · below threshold {n('below_threshold')} · dropped {n('dropped')} · "
                f"errors {n('error')} · deferred {n('deferred')}")
    return f"Submitted {n('applied')} · verify {n('verify_manually')} · parked {n('parked')} · needs account {n('needs_account')}"


def _row(o: Outcome) -> str:
    label = _text(f"{o.company} - {o.title}")
    link = _https_url(o.url)
    bits = [f"[{label}]({link})" if link else label]
    if o.score is not None:
        bits.append(f"fit {o.score}")
    if o.reason:
        bits.append(_text(o.reason))
    if o.folder:
        bits.append("`" + _NEWLINES.sub(" ", str(o.folder)).replace("`", "'") + "`")
    return "- " + " · ".join(bits)


def write_digest(path: Path, day: date, outcomes, stats: dict, notes: list) -> str:
    lines = [f"# Autopilot digest {day.isoformat()}", "", summary_line(outcomes), "",
             "Scrape: " + ", ".join(f"{_text(k)} {_text(v)}" for k, v in stats.items()), ""]
    for status, title in SECTIONS:
        group = [o for o in outcomes if o.status == status]
        if group:
            lines += [f"## {title}", "", *[_row(o) for o in group], ""]
    for status, title in (("below_threshold", "Below threshold"), ("dropped", "Dropped (veto / ineligible)")):
        group = [o for o in outcomes if o.status == status]
        if group:
            lines += [f"## {title} ({len(group)})", "", *[_row(o) for o in group], ""]
    known = {s for s, _ in SECTIONS} | {"below_threshold", "dropped"}
    other = [o for o in outcomes if o.status not in known]
    if other:
        lines += ["## Other", "", *[_row(o) + f" · status {_text(o.status)}" for o in other], ""]
    if notes:
        lines += ["## Notes", "", *[f"- {_text(n)}" for n in notes], ""]
    md = "\n".join(lines)

    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    try:
        tmp.write_text(md, encoding="utf-8")
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)
    return md


# Windows toast through Windows PowerShell's registered app id. Title and message arrive in environment variables and
# are XML-escaped inside the script, never spliced into it.
_WIN_TOAST = r"""
$ErrorActionPreference = 'Stop'
[void][Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime]
[void][Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom, ContentType = WindowsRuntime]
$t = [Security.SecurityElement]::Escape($env:AUTOPILOT_NOTIFY_TITLE)
$m = [Security.SecurityElement]::Escape($env:AUTOPILOT_NOTIFY_MESSAGE)
$x = New-Object Windows.Data.Xml.Dom.XmlDocument
$x.LoadXml("<toast><visual><binding template='ToastGeneric'><text>$t</text><text>$m</text></binding></visual></toast>")
$app = '{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\WindowsPowerShell\v1.0\powershell.exe'
[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($app).Show([Windows.UI.Notifications.ToastNotification]::new($x))
"""


def notify(title: str, message: str, run=subprocess.run) -> None:
    """Show a desktop notification. Title and message are passed as argv (macOS) or environment variables
    (Windows), never spliced into the script."""
    kwargs = {}
    if compat.IS_WINDOWS:
        argv = ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", _WIN_TOAST]
        kwargs["env"] = {**os.environ, "AUTOPILOT_NOTIFY_TITLE": title, "AUTOPILOT_NOTIFY_MESSAGE": message}
    else:
        argv = [
            "osascript",
            "-e", "on run argv",
            "-e", "display notification (item 2 of argv) with title (item 1 of argv)",
            "-e", "end run",
            title,
            message,
        ]
    try:
        run(argv, check=False, timeout=10, **kwargs)
    except Exception:
        pass
