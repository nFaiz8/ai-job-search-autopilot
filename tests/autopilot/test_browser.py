import tempfile
import unittest
from pathlib import Path

from autopilot.browser import open_browser, plain_user_agent
from autopilot.paths import Settings
from tests.autopilot.helpers import requires_playwright


class PlainUserAgent(unittest.TestCase):
    def test_headless_marker_is_replaced(self):
        ua = "Mozilla/5.0 (Macintosh) AppleWebKit/537.36 (KHTML, like Gecko) HeadlessChrome/130.0.6723.31 Safari/537.36"
        self.assertEqual(plain_user_agent(ua), ua.replace("HeadlessChrome/", "Chrome/"))

    def test_plain_agent_is_unchanged(self):
        ua = "Mozilla/5.0 (Macintosh) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.6723.31 Safari/537.36"
        self.assertEqual(plain_user_agent(ua), ua)


@requires_playwright
class WindowlessBrowser(unittest.TestCase):
    def test_default_run_has_no_headless_tells(self):
        with tempfile.TemporaryDirectory() as tmp:
            s = Settings.for_root(Path(tmp))
            with open_browser(s) as ctx:
                page = ctx.new_page()
                page.set_content("<p>x</p>")
                ua = page.evaluate("navigator.userAgent")
                self.assertNotIn("Headless", ua)
                self.assertIn("Chrome/", ua)
                self.assertGreater(page.evaluate("navigator.plugins.length"), 0)   # old headless reports 0
