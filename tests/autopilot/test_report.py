import os
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

from autopilot import compat
from autopilot.report import Outcome, notify, summary_line, write_digest

OUT = [
    Outcome("Atoms", "EE Intern", "https://a", "applied", 82, "", "submit/atoms_ee_intern"),
    Outcome("Mill", "EE Intern", "https://m", "verify_manually", 75, "no confirmation within 30s"),
    Outcome("Zoox", "HW Intern", "https://z", "parked", 70, "visible CAPTCHA challenge"),
    Outcome("NVIDIA", "HW Intern", "https://n", "needs_account", 77, "ATS other needs an account"),
    Outcome("Acme", "Test Intern", "https://x", "below_threshold", 40, "fit 40"),
    Outcome("Anduril", "EE Intern", "https://d", "dropped", None, "veto: defense"),
]

INJECTION = 'x" & (do shell script "echo pwned") & "'


def _digest(outcomes, notes=()):
    p = Path(tempfile.mkdtemp()) / "digest.md"
    return write_digest(p, date(2026, 10, 15), outcomes, {"new": 1}, list(notes))


class Report(unittest.TestCase):
    def test_summary_line(self):
        self.assertEqual(summary_line(OUT), "Submitted 1 · verify 1 · parked 1 · needs account 1")

    def test_digest_orders_urgent_first(self):
        p = Path(tempfile.mkdtemp()) / "digest.md"
        md = write_digest(p, date(2026, 10, 15), OUT, {"new": 6, "known": 20}, ["Zipline posting says 3 per 30 days"])
        self.assertEqual(p.read_text(), md)
        self.assertLess(md.index("## Verify manually"), md.index("## Submitted"))
        self.assertIn("[Atoms - EE Intern](https://a)", md)
        self.assertIn("visible CAPTCHA challenge", md)
        self.assertIn("Zipline posting says 3 per 30 days", md)
        self.assertIn("Below threshold (1)", md)

    def test_notify_passes_text_as_argv_only(self):
        calls = []
        with mock.patch.object(compat, "IS_WINDOWS", False):
            notify(INJECTION, "Submitted 1", run=lambda cmd, **kw: calls.append((cmd, kw)))
        cmd, kw = calls[0]
        self.assertEqual(cmd[0], "osascript")
        self.assertEqual(cmd[-2:], [INJECTION, "Submitted 1"])
        scripts = [cmd[i + 1] for i, a in enumerate(cmd) if a == "-e"]
        for script in scripts:
            self.assertNotIn(INJECTION, script)
            self.assertNotIn("pwned", script)
        self.assertEqual(kw, {"check": False, "timeout": 10})

    def test_windows_notify_passes_text_in_the_environment_only(self):
        calls = []
        with mock.patch.object(compat, "IS_WINDOWS", True):
            notify(INJECTION, "Submitted 1", run=lambda cmd, **kw: calls.append((cmd, kw)))
        cmd, kw = calls[0]
        self.assertEqual(cmd[0], "powershell.exe")
        self.assertNotIn(INJECTION, " ".join(cmd))
        self.assertEqual((kw["env"]["AUTOPILOT_NOTIFY_TITLE"], kw["env"]["AUTOPILOT_NOTIFY_MESSAGE"]),
                         (INJECTION, "Submitted 1"))

    def test_notify_swallows_failure(self):
        def boom(cmd, **kw):
            raise OSError("osascript missing")

        notify("t", "m", run=boom)  # must not raise

    def test_company_and_title_cannot_break_out_of_the_link(self):
        o = Outcome("Evil\n# Injected heading", "A|B [x](https://evil) `y`", "https://ok", "applied", 90)
        md = _digest([o])
        self.assertNotIn("\n# Injected", md)
        self.assertEqual([l for l in md.splitlines() if l.startswith("#")][0], "# Autopilot digest 2026-10-15")
        row = [l for l in md.splitlines() if l.startswith("- ")][0]
        self.assertNotIn("\n", row)
        self.assertIn("Evil # Injected heading", row)
        self.assertIn("A\\|B", row)
        self.assertIn("\\[x\\]", row)

    def test_pipe_in_reason_is_escaped(self):
        o = Outcome("Co", "Role", "https://ok", "parked", 70, "a | b\nc")
        row = [l for l in _digest([o]).splitlines() if l.startswith("- ")][0]
        self.assertIn("a \\| b c", row)

    def test_newline_in_note_cannot_start_a_heading(self):
        md = _digest([], notes=["fine\n## Fake section"])
        self.assertNotIn("\n## Fake section", md)
        self.assertIn("- fine ## Fake section", md)

    def test_non_https_url_is_plain_text(self):
        for bad in ("http://insecure.example", "javascript:alert(1)", "ftp://x", "https://", "https://x)[y](https://evil"):
            o = Outcome("Co", "Role", bad, "applied", 80)
            md = _digest([o])
            self.assertNotIn("](", md, bad)
            self.assertIn("Co - Role", md)

    def test_https_url_stays_a_link(self):
        md = _digest([Outcome("Co", "Role", "https://jobs.example/a", "applied", 80)])
        self.assertIn("[Co - Role](https://jobs.example/a)", md)

    def test_write_digest_is_atomic_and_creates_parents(self):
        p = Path(tempfile.mkdtemp()) / "deep" / "nested" / "digest.md"
        md = write_digest(p, date(2026, 10, 15), OUT, {}, [])
        self.assertEqual(p.read_text(encoding="utf-8"), md)
        self.assertFalse(p.with_name(p.name + ".tmp").exists())

    def test_failed_replace_keeps_previous_digest(self):
        p = Path(tempfile.mkdtemp()) / "digest.md"
        p.write_text("previous", encoding="utf-8")
        with mock.patch("autopilot.report.os.replace", side_effect=OSError("disk gone")):
            with self.assertRaises(OSError):
                write_digest(p, date(2026, 10, 15), OUT, {}, [])
        self.assertEqual(p.read_text(encoding="utf-8"), "previous")
        self.assertFalse(p.with_name("digest.md.tmp").exists())

    def test_unknown_status_still_listed(self):
        p = Path(tempfile.mkdtemp()) / "digest.md"
        md = write_digest(p, date(2026, 10, 15), [Outcome(company="Odd", title="EE Intern",
                                                          url="https://x.example/1", status="applyed")], {}, [])
        self.assertIn("## Other", md)
        self.assertIn("Odd - EE Intern", md)
        self.assertIn("status applyed", md)


if __name__ == "__main__":
    unittest.main()
