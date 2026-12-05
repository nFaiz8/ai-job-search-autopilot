import os
import unittest
from types import SimpleNamespace
from unittest import mock

from autopilot.routing import Route, route


def ev(**kw):
    base = dict(veto="pass", veto_reason="", eligible=True, ineligible_reason="", score=80)
    base.update(kw)
    return SimpleNamespace(**base)


class ChromeAtsEnv(unittest.TestCase):
    def test_greenhouse_is_auto_by_default(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("AUTOPILOT_CHROME_ATS", None)
            self.assertEqual(route(ev(), "greenhouse")[0], Route.AUTO)

    def test_env_sends_greenhouse_to_chrome(self):
        with mock.patch.dict(os.environ, {"AUTOPILOT_CHROME_ATS": "Greenhouse, lever"}):
            r, why = route(ev(), "greenhouse")
            self.assertEqual(r, Route.NEEDS_ACCOUNT)
            self.assertIn("Chrome stage", why)
            self.assertEqual(route(ev(), "workday")[0], Route.AUTO)

    def test_env_never_overrides_veto_or_threshold(self):
        with mock.patch.dict(os.environ, {"AUTOPILOT_CHROME_ATS": "greenhouse"}):
            self.assertEqual(route(ev(veto="fail"), "greenhouse")[0], Route.DROP)
            self.assertEqual(route(ev(score=10), "greenhouse")[0], Route.BELOW)


if __name__ == "__main__":
    unittest.main()
