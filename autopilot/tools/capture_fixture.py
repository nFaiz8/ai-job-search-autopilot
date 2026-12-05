"""Save a blank application form (rendered DOM, scripts stripped) plus its schema JSON, for adapter tests.
Usage: autopilot/.venv/bin/python -m autopilot.tools.capture_fixture <url> tests/autopilot/fixtures/<name>"""
import json
import re
import sys
from pathlib import Path

from autopilot.ats import detect_ats

SERIALIZE_JS = """() => { const roots = [];
  const walk = n => { if (n.shadowRoot) { roots.push(n.shadowRoot); walk(n.shadowRoot); }
                      for (const c of n.children || []) walk(c); };
  walk(document.documentElement);
  return document.documentElement.getHTML({shadowRoots: roots}); }"""


def sanitize(html: str) -> str:
    """Strip everything executable: script/noscript blocks, inline handlers, javascript: URLs."""
    html = re.sub(r"<(script|noscript)\b[^>]*>.*?</\1\s*>", "", html, flags=re.S | re.I)
    html = re.sub(r"""\s+on\w+\s*=\s*(?:"[^"]*"|'[^']*'|[^\s>]+)""", "", html, flags=re.I)
    html = re.sub(r"""\s+(?:href|src)\s*=\s*(?:"\s*javascript:[^"]*"|'\s*javascript:[^']*'|javascript:[^\s>]*)""",
                  "", html, flags=re.I)
    return html


def capture(url: str, out: Path) -> None:
    from playwright.sync_api import sync_playwright
    out = Path(out)
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=False)
        page = browser.new_page()
        page.goto(url, wait_until="networkidle")
        page.wait_for_timeout(3000)
        html = page.evaluate(SERIALIZE_JS)       # keeps open shadow roots as declarative <template>s
        html = "<!doctype html>" + sanitize(html)
        out.with_suffix(".html").write_text(html, encoding="utf-8")
        browser.close()
    ats = detect_ats(url)
    if ats == "greenhouse":
        from autopilot.adapters import greenhouse
        schema = greenhouse.fetch_json(greenhouse.api_url(url))
    elif ats == "ashby":
        from autopilot.adapters import ashby
        schema = ashby.fetch_form(url)
    else:
        return
    out.with_suffix(".json").write_text(json.dumps(schema, indent=1), encoding="utf-8")


if __name__ == "__main__":
    capture(sys.argv[1], Path(sys.argv[2]))
