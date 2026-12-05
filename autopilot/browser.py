"""One persistent Chromium profile for every autopilot run (separate from the user's Chrome).

Without settings.headed the browser runs in Chromium's new headless mode: the full browser, no window. Its user
agent still says "HeadlessChrome", which bot checks key on, so it is relaunched with the plain Chrome string."""
from contextlib import contextmanager

VIEWPORT = {"width": 1280, "height": 900}


def _launch(p, settings, user_agent=None):
    # Playwright 1.48's headless=True is the old headless mode; --headless=new with headless=False is the new one.
    args = [] if settings.headed else ["--headless=new"]
    extra = {"user_agent": user_agent} if user_agent else {}
    return p.chromium.launch_persistent_context(
        str(settings.browser_profile), headless=False, args=args, viewport=VIEWPORT, **extra)


def plain_user_agent(ua: str) -> str:
    return ua.replace("HeadlessChrome/", "Chrome/")


@contextmanager
def open_browser(settings):
    from playwright.sync_api import sync_playwright
    settings.browser_profile.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as p:
        ctx = _launch(p, settings)
        if not settings.headed:
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            ua = page.evaluate("navigator.userAgent")
            if plain_user_agent(ua) != ua:
                ctx.close()
                ctx = _launch(p, settings, plain_user_agent(ua))
        ctx.set_default_timeout(20000)
        try:
            yield ctx
        finally:
            ctx.close()


def page_text(ctx, url: str) -> str:
    page = ctx.new_page()
    try:
        page.goto(url, wait_until="domcontentloaded")
        page.wait_for_timeout(2500)
        return page.inner_text("body")
    finally:
        page.close()
