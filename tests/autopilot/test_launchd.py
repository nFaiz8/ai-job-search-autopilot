import os
import plistlib
import unittest
from pathlib import Path

AP = Path(__file__).resolve().parents[2] / "autopilot"


class Launchd(unittest.TestCase):
    def load(self, label):
        text = (AP / "launchd" / f"{label}.plist.template").read_text().replace("__REPO__", str(AP.parent))
        return plistlib.loads(text.encode())

    def test_plist(self):
        pl = self.load("com.autopilot.daily")
        self.assertEqual(pl["Label"], "com.autopilot.daily")
        self.assertEqual(pl["StartCalendarInterval"], {"Hour": 9, "Minute": 0})
        script = Path(pl["ProgramArguments"][-1])
        self.assertEqual(script, AP / "run_daily.sh")
        self.assertTrue(os.access(script, os.X_OK))

    def test_review_sync_every_15_minutes(self):
        pl = self.load("com.autopilot.review-sync")
        self.assertEqual(pl["StartInterval"], 900)
        self.assertEqual(pl["ProgramArguments"][-2:], ["autopilot.review_page", "sync"])

    def test_templates_carry_no_home_path(self):
        for t in (AP / "launchd").glob("*.plist.template"):
            self.assertNotIn("/Users/", t.read_text(), t.name)

    def test_run_daily_sets_path_and_caffeinate(self):
        text = (AP / "run_daily.sh").read_text()
        self.assertIn("Library/TinyTeX/bin/universal-darwin", text)
        self.assertIn("caffeinate -i", text)
        self.assertIn("-m autopilot.run", text)
