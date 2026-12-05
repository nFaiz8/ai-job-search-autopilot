"""Workday candidate experience: account sign-in/creation, email verification, multi-page wizard.

Built against two real captured sign-in/create-account pages (see tests/autopilot/fixtures/workday_*) and a SYNTHETIC
wizard page. Everything past the sign-in page (wizard steps, My Experience panels, review/submit) is unverified against
a real Workday DOM and is written to Park whenever a read-back disagrees.
"""
import json
import re
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from urllib.parse import urlsplit

from autopilot import vault
from autopilot.adapters import register
from autopilot.adapters.base import Adapter, Park, _norm
from autopilot.ats import workday_tenant
from autopilot.paths import APPLY_EMAIL

ACCOUNT_FORM_MS = 20000

SEL = {
    "apply": '[data-automation-id="adventureButton"]',
    "apply_manually": '[data-automation-id="applyManually"]',
    # Some tenants first ask how to sign in (Google / Apple / LinkedIn / email); only email is ever chosen.
    "email_choice": 'button:text-matches("^\\s*sign in with email\\s*$", "i")',
    "create_link": '[data-automation-id="createAccountLink"]',
    "sign_in_link": '[data-automation-id="signInLink"]',
    "email": 'input[data-automation-id="email"]',
    "password": 'input[data-automation-id="password"]',
    "verify_password": 'input[data-automation-id="verifyPassword"]',
    "create_checkbox": 'input[data-automation-id="createAccountCheckbox"]',
    "any_checkbox": 'input[type="checkbox"]',
    "create_submit": '[data-automation-id="createAccountSubmitButton"]',
    "sign_in_submit": '[data-automation-id="signInSubmitButton"]',
    "error": '[data-automation-id="errorMessage"], [data-automation-id="inputAlert"]',
    "next": '[data-automation-id="pageFooterNextButton"], [data-automation-id="bottom-navigation-next-button"]',
    # Final submit = the same footer button, but only when its text is exactly "Submit" (never "Save and Continue").
    "submit": ('[data-automation-id="pageFooterNextButton"]:text-matches("^\\\\s*submit\\\\s*$", "i"), '
               '[data-automation-id="bottom-navigation-next-button"]:text-matches("^\\\\s*submit\\\\s*$", "i")'),
    "step": '[data-automation-id="progressBarActiveStep"]',
    "file": 'input[data-automation-id="file-upload-input-ref"]',
    "work_section": '[aria-labelledby*="Work-Experience"]',
    "edu_section": '[aria-labelledby*="Education"]',
    "work_panel": '[data-automation-id^="workExperience-"]',
    "edu_panel": '[data-automation-id^="education-"]',
    "panel_delete": '[data-automation-id="panel-set-delete-button"]',
    "add": 'button[data-automation-id="Add"]',
    "add_text": 'button:has-text("Add")',
    "month": '[data-automation-id="dateSectionMonth-input"]',
    "day": '[data-automation-id="dateSectionDay-input"]',
    "year": '[data-automation-id="dateSectionYear-input"]',
    "signed_on": '[data-automation-id="formField-dateSignedOn"]',
}
VERIFY_TEXT = re.compile(r"verify your (account|email)|verification email|activate your account", re.I)
REVIEW_STEP = re.compile(r"\breview\b", re.I)
# The one checkbox on the create-account page we may tick: the standard data-privacy / terms consent.
CONSENT_OK = re.compile(r"^\W*(yes,?\s*)?i\s+(have\s+read\s+and\s+)?(consent|agree|accept)\b.*\b(terms|privacy|data)\b", re.I)
CONSENT_DENY = re.compile(r"arbitrat|marketing|newsletter|promotion|sms|text messag|waive|class action|"
                          r"third[- ]part|sell|share my|commercial|advertis|survey", re.I)
SHOWN_JS = "e => e.innerText + ' ' + [...e.querySelectorAll('input')].map(i => i.value).join(' ')"
LOCKED_MSG = "Workday sign-in failed twice - check the account manually"


def exists_manual_msg(tenant: str) -> str:
    return (f"Workday {tenant}: an account already exists for {APPLY_EMAIL} that autopilot did not create - sign in "
            f"by hand once, save the real password as Keychain item autopilot-workday-{tenant}, then change this "
            "tenant's status in autopilot/accounts.csv from exists-manual to active")
STEP_TIMEOUT_MS = 20000

CONSENT_JS = """e => { const n = s => (s || '').replace(/\\s+/g, ' ').trim();
  const ls = e.labels ? [...e.labels].map(l => n(l.innerText)) : [];
  return ls.length ? ls.join(' ') : n((e.closest('[data-automation-id^="formField"]') || e.parentElement || e).innerText); }"""


def load_profile(path: Path) -> dict:
    prof = json.loads(Path(path).read_text(encoding="utf-8"))
    if not prof["address"].get("line1") or prof["address"]["line1"].startswith("<"):
        raise Park("autopilot/profile.json address.line1 is empty")
    for e in prof["education"]:
        if not degree_labels(e):
            raise Park("autopilot/profile.json education degree is empty")
    return prof


def degree_labels(edu: dict) -> list:
    """Acceptable Degree-dropdown labels for one education entry, in preference order. profile.json may give one
    label or a list of equivalent truthful labels (tenants word the same degree differently). [] when unusable."""
    raw = edu.get("degree")
    labels = [raw] if isinstance(raw, str) else raw if isinstance(raw, list) else []
    if not labels or any(not isinstance(x, str) or not x.strip() or x.strip().startswith("<") for x in labels):
        return []
    return [x.strip() for x in labels]


def tenant_of(url: str) -> str:
    """The Workday tenant for a posting URL, or Park. Data-center labels (wd5) and www are not tenants."""
    tenant = workday_tenant(url)
    if not tenant:
        raise Park(f"cannot read Workday tenant from {url}")
    try:
        tenant = vault.validate_tenant(tenant)   # same validation the Keychain layer applies
    except ValueError:
        raise Park(f"cannot read Workday tenant from {url}") from None
    return tenant


def _today() -> str:
    return date.today().isoformat()


def _split_status(status: str | None) -> tuple:
    """'signin-failed-1@2026-10-14' -> ('signin-failed-1', '2026-10-14'). Other statuses carry no date."""
    base, _, day = (status or "").partition("@")
    return base or None, day or None


def host_allowed(link: str, host: str) -> bool:
    try:
        parts = urlsplit(link)
    except ValueError:
        return False
    h = (parts.hostname or "").lower()
    host = (host or "").lower()
    return (parts.scheme == "https" and not parts.username and not parts.password and bool(h) and bool(host)
            and (h == host or h.endswith("." + host)))


def _click(page, sel: str) -> None:
    page.locator(sel).first.click(force=True)


def _seg_value(seg) -> str:
    return (seg.inner_text() or "").strip() or (seg.get_attribute("aria-valuenow") or "").strip()


def _type_date(page, container, mm: str | None = None, dd: str | None = None, yyyy: str | None = None) -> None:
    """Type date segments, then read each one back; Park if any differs."""
    for part, val in (("month", mm), ("day", dd), ("year", yyyy)):
        if val:
            seg = container.locator(SEL[part]).first
            seg.click(force=True)
            page.keyboard.type(val)
    for part, val in (("month", mm), ("day", dd), ("year", yyyy)):
        if val:
            got = _seg_value(container.locator(SEL[part]).first)
            if not got.isdigit() or int(got) != int(val):
                raise Park(f"Workday date {part} read back '{got}', expected '{val}'")


def _fill_checked(loc, value: str, what: str) -> None:
    loc.first.fill(value)
    if _norm(loc.first.input_value()) != _norm(value):
        raise Park(f"Workday {what} did not stick")


@register
class Workday(Adapter):
    name = "workday"
    SUBMIT = SEL["submit"]
    # No bare "congratulations": too broad. The base also requires the wizard's submit control to be gone.
    CONFIRM_TEXT = re.compile(r"application (has been )?submitted|thank you for applying", re.I)
    STEP_TIMEOUT_MS = STEP_TIMEOUT_MS
    final_page_may_be_empty = True       # the Review step is a read-only summary: no fields to dump

    # Tenants a sign-in was attempted for in this process. One run is one process, and get_adapter() builds a new
    # instance per posting, so the guard must live on the class.
    _attempted: set = set()

    def __init__(self):
        self._saw_experience = False

    @classmethod
    def reset_run(cls) -> None:
        cls._attempted.clear()

    # ---- account ------------------------------------------------------
    def open(self, page, url: str) -> None:
        super().open(page, url)
        tenant_of(url)                                    # refuse unreadable tenants before any click
        page.wait_for_timeout(2000)
        self._park_on_blockers(page)
        self._enter_apply_flow(page)
        self._park_on_blockers(page)
        self.sign_in(page, url)

    def _park_on_blockers(self, page) -> None:
        found = self.blockers(page)
        if found:
            raise Park("Workday blocked: " + "; ".join(found))

    def _enter_apply_flow(self, page) -> None:
        if not page.locator(SEL["apply"]).count():
            raise Park("Workday apply button not found")
        _click(page, SEL["apply"])
        page.wait_for_timeout(1500)
        if page.locator(SEL["apply_manually"]).count():
            _click(page, SEL["apply_manually"])
            page.wait_for_timeout(2500)
        # The sign-in / create-account form renders late on real tenants (over 4 s at amat, 2026-10-15).
        try:
            page.wait_for_selector(", ".join(SEL[k] for k in ("email", "create_link", "sign_in_link", "email_choice")),
                                   state="attached", timeout=ACCOUNT_FORM_MS)
        except Exception:  # noqa: BLE001 - sign_in() parks with the precise reason
            pass
        self._choose_email(page)

    def _choose_email(self, page) -> None:
        if page.locator(SEL["email_choice"]).count() and not page.locator(SEL["password"]).count():
            _click(page, SEL["email_choice"])
            page.wait_for_timeout(2500)

    def sign_in(self, page, url: str) -> None:
        if not self.deps.get("profile"):
            raise Park("autopilot/profile.json is incomplete - Workday applications are paused until it is filled")
        tenant = tenant_of(url)
        accounts = self.deps["accounts"]
        row = accounts.get(tenant)
        status, failed_on = _split_status((row or {}).get("status"))
        pw = vault.get_password(tenant)
        if status == "locked":
            raise Park(LOCKED_MSG)
        if status == "exists-manual":                  # the stored password is not this account's: never try it
            raise Park(exists_manual_msg(tenant))
        if status == "create-unconfirmed":             # never hammer a sign-up form that would not answer
            raise Park(f"Workday {tenant}: the site never confirmed the account - create it by hand")
        if status == "signin-failed-1" and failed_on == _today():
            raise Park(f"Workday {tenant}: sign-in already failed today - not retrying until tomorrow")
        if pw is None and row:
            raise Park(f"Workday {tenant}: Accounts has a row but Keychain has no password (lost password) - "
                       "reset it by hand and save the new password to Keychain")
        if pw is None:
            self._create(page, tenant, url)
            return
        if status == "pending-verify":
            self._verify(page, tenant, url, since=datetime.now() - timedelta(days=2))
        self._sign_in_with(page, tenant, url, pw, status)

    def _consent_check(self, page) -> None:
        """Tick the data-privacy consent only if it is the single checkbox and its text is the standard consent."""
        boxes = page.locator(SEL["any_checkbox"]).count()
        has = page.locator(SEL["create_checkbox"]).count()
        if boxes > has:
            raise Park("Workday create-account page has an unrecognised checkbox - not ticking anything")
        if not has:
            return
        text = page.locator(SEL["create_checkbox"]).first.evaluate(CONSENT_JS)
        if not CONSENT_OK.search(text or "") or CONSENT_DENY.search(text or ""):
            raise Park(f"Workday create-account consent is not the standard privacy consent: {(text or '')[:120]!r}")
        box = page.locator(SEL["create_checkbox"]).first
        box.set_checked(True, force=True)
        if not box.is_checked():
            raise Park("Workday consent checkbox did not tick")

    def _create(self, page, tenant: str, url: str) -> None:
        accounts = self.deps["accounts"]
        if page.locator(SEL["create_link"]).count() and not page.locator(SEL["verify_password"]).count():
            _click(page, SEL["create_link"])
            page.wait_for_timeout(1500)
        if not (page.locator(SEL["verify_password"]).count() and page.locator(SEL["create_submit"]).count()):
            raise Park(f"Workday {tenant}: create-account form not found")
        self._consent_check(page)                        # may Park; nothing has been stored yet
        started = datetime.now() - timedelta(minutes=1)
        pw = vault.new_password(tenant)                  # stored BEFORE the create form is submitted
        accounts.set(tenant, url, "create-unconfirmed")  # until the site answers; pending-verify only once it does
        page.locator(SEL["email"]).first.fill(APPLY_EMAIL)
        page.locator(SEL["password"]).first.fill(pw)
        page.locator(SEL["verify_password"]).first.fill(pw)
        _click(page, SEL["create_submit"])
        page.wait_for_timeout(4000)
        err = " ".join(page.locator(SEL["error"]).all_inner_texts()).strip()
        if re.search(r"already exists|already in use", err, re.I):
            accounts.set(tenant, url, "exists-manual")
            raise Park(f"Workday {tenant}: an account already exists for {APPLY_EMAIL}; the password just generated "
                       f"does not belong to it. Delete or replace the stored Keychain item autopilot-workday-{tenant} "
                       "with the real password (sign in by hand once), then change this tenant's status in "
                       "autopilot/accounts.csv from exists-manual to active")
        if err:
            raise Park(f"Workday {tenant}: account creation failed: {err[:200]}")
        if VERIFY_TEXT.search(page.inner_text("body")):
            self._verify(page, tenant, url, since=started)
            self._sign_in_with(page, tenant, url, pw, "pending-verify")
        elif page.locator(SEL["password"]).count():
            seen = self.blockers(page) + [s.strip() for s in page.locator('[role="alert"]').all_inner_texts() if s.strip()]
            raise Park(f"Workday {tenant}: account creation did not complete (still on the form)"
                       + (f": {'; '.join(seen)[:200]}" if seen else ""))
        else:
            accounts.set(tenant, url, "active")

    def _verify(self, page, tenant: str, url: str, since: datetime) -> None:
        host = urlsplit(url).hostname
        self.deps["accounts"].set(tenant, url, "pending-verify")
        link = self.deps["find_link"](sender_domains=["myworkday.com", "otp.workday.com", f"{tenant}.com"], since=since, link_host=host)
        if not link:
            raise Park(f"Workday {tenant}: verify email - no verification link arrived within 5 minutes")
        if not host_allowed(link, host):
            raise Park(f"Workday {tenant}: verification link is not on {host}")
        page.goto(link, wait_until="domcontentloaded")
        page.wait_for_timeout(3000)
        page.goto(url, wait_until="domcontentloaded")
        page.wait_for_timeout(2000)
        self._park_on_blockers(page)
        self._enter_apply_flow(page)

    def _fail_sign_in(self, tenant: str, url: str, prior: str | None) -> None:
        accounts = self.deps["accounts"]
        if prior == "signin-failed-1":
            accounts.set(tenant, url, "locked")
            raise Park(LOCKED_MSG)
        accounts.set(tenant, url, f"signin-failed-1@{_today()}")
        raise Park(f"Workday {tenant}: sign-in failed (1 of 2 allowed) - not retrying this run")

    def _sign_in_with(self, page, tenant: str, url: str, pw: str, prior: str | None) -> None:
        """At most ONE sign-in attempt per tenant per run. Never falls through to account creation."""
        accounts = self.deps["accounts"]
        if not page.locator(SEL["password"]).count():
            if not page.locator(SEL["step"]).count():
                raise Park(f"Workday {tenant}: neither a sign-in form nor the application wizard is showing")
            if accounts.get(tenant):
                accounts.set(tenant, url, "active")        # already signed in
            return
        if tenant in self._attempted:
            raise Park(f"Workday {tenant}: already attempted a sign-in this run")
        if page.locator(SEL["verify_password"]).count():     # create-account form showing: switch to sign-in
            if not page.locator(SEL["sign_in_link"]).count():
                raise Park(f"Workday {tenant}: sign-in link not found")
            _click(page, SEL["sign_in_link"])
            page.wait_for_timeout(1500)
        if not page.locator(SEL["sign_in_submit"]).count():
            raise Park(f"Workday {tenant}: sign-in form not found")
        self._attempted.add(tenant)
        page.locator(SEL["email"]).first.fill(APPLY_EMAIL)
        page.locator(SEL["password"]).first.fill(pw)
        _click(page, SEL["sign_in_submit"])
        page.wait_for_timeout(4000)
        body = page.inner_text("body")
        err = " ".join(page.locator(SEL["error"]).all_inner_texts()).strip()
        signed_in = not page.locator(SEL["password"]).count() and bool(page.locator(SEL["step"]).count())
        if signed_in and not err:
            self._attempted.discard(tenant)                # success: a later posting may sign in again if needed
            accounts.set(tenant, url, "active")
            return
        if VERIFY_TEXT.search(body) and not err:
            self._verify(page, tenant, url, since=datetime.now() - timedelta(days=3))
            raise Park(f"Workday {tenant}: email verified - signing in on the next run")
        if err or page.locator(SEL["password"]).count():
            self._fail_sign_in(tenant, url, prior)
        raise Park(f"Workday {tenant}: could not confirm the sign-in result - not counted as a failure, not retried")

    # ---- wizard ------------------------------------------------------
    def step_name(self, page) -> str:
        loc = page.locator(SEL["step"])
        return loc.first.inner_text().strip() if loc.count() else ""

    def prepare_page(self, page, ctx: dict) -> None:
        step = self.step_name(page).lower()
        if "experience" in step:
            self._rebuild_experience(page)
        if page.locator(SEL["signed_on"]).count():
            t = date.today()
            _type_date(page, page.locator(SEL["signed_on"]).first, f"{t.month:02d}", f"{t.day:02d}", str(t.year))
            page.locator(SEL["signed_on"]).first.evaluate("e => e.setAttribute('data-autopilot-skip', '')")

    def _rebuild_experience(self, page) -> None:
        """Honesty rule: the résumé parse may add entries the profile does not contain. Delete every parsed panel,
        re-add from profile.json, then read everything back and Park on any difference."""
        prof = self.deps["profile"]
        files = self.deps["files"]
        if page.locator(SEL["file"]).count():
            page.locator(SEL["file"]).first.set_input_files(files["@cv"])
            page.wait_for_timeout(6000)                   # resume parse adds panels; they are replaced below
        for section in (SEL["work_section"], SEL["edu_section"]):
            for _ in range(30):
                dels = page.locator(f"{section} {SEL['panel_delete']}")
                if not dels.count():
                    break
                dels.first.click(force=True)
                page.wait_for_timeout(500)
            if page.locator(f"{section} {SEL['panel_delete']}").count():
                raise Park("could not clear parsed My Experience entries")
        for job in prof["work"]:
            panel = self._add_panel(page, SEL["work_section"], SEL["work_panel"])
            _fill_checked(panel.locator('[data-automation-id="jobTitle"]'), job["title"], "job title")
            _fill_checked(panel.locator('[data-automation-id="company"]'), job["company"], "company")
            if panel.locator('[data-automation-id="location"]').count():
                _fill_checked(panel.locator('[data-automation-id="location"]'), job["location"], "job location")
            mm, yy = job["start"].split("/")
            _type_date(page, panel.locator('[data-automation-id="formField-startDate"]'), mm=mm, yyyy=yy)
            if job["end"] is None:
                cb = panel.locator('[data-automation-id="currentlyWorkHere"]').first
                cb.set_checked(True, force=True)
                if not cb.is_checked():
                    raise Park("Workday 'I currently work here' did not tick")
            else:
                mm, yy = job["end"].split("/")
                _type_date(page, panel.locator('[data-automation-id="formField-endDate"]'), mm=mm, yyyy=yy)
            if panel.locator('[data-automation-id="description"]').count():
                _fill_checked(panel.locator('[data-automation-id="description"]'), job["description"], "job description")
        for edu in prof["education"]:
            panel = self._add_panel(page, SEL["edu_section"], SEL["edu_panel"])
            self._typeahead(panel, page, '[data-automation-id="formField-school"]', edu["school"])
            self._listbox(panel, page, '[data-automation-id="formField-degree"]', degree_labels(edu))
            if panel.locator('[data-automation-id="formField-fieldOfStudy"]').count():
                self._typeahead(panel, page, '[data-automation-id="formField-fieldOfStudy"]', edu["field"])
            for key, yy in (("formField-firstYearAttended", edu["from_year"]), ("formField-lastYearAttended", edu["to_year"])):
                box = panel.locator(f'[data-automation-id="{key}"]')
                if box.count():
                    _type_date(page, box, yyyy=yy)
        self._verify_experience(page, prof)
        self._saw_experience = True
        for section in (SEL["work_section"], SEL["edu_section"]):
            if page.locator(section).count() != 1:
                raise Park(f"My Experience: expected exactly one section matching {section}")
        for section in (SEL["work_section"], SEL["edu_section"], SEL["file"]):
            page.locator(section).evaluate_all("els => els.forEach(e => e.setAttribute('data-autopilot-skip', ''))")

    def _recheck_experience(self, page) -> None:
        """A late résumé parse can add panels after the rebuild. Re-read the panels while they are in the DOM."""
        if not self._saw_experience or not self.deps.get("profile"):
            return
        if page.locator(SEL["work_section"]).count() or page.locator(SEL["edu_section"]).count() \
                or page.locator(SEL["work_panel"]).count() or page.locator(SEL["edu_panel"]).count():
            self._verify_experience(page, self.deps["profile"])

    def _verify_experience(self, page, prof: dict) -> None:
        """Read the rebuilt panels back. Any count/title/company/school/degree difference from profile.json Parks."""
        work = page.locator(f"{SEL['work_section']} {SEL['work_panel']}")
        if work.count() != len(prof["work"]) or page.locator(f"{SEL['work_section']} {SEL['panel_delete']}").count() != len(prof["work"]):
            raise Park(f"My Experience has {work.count()} work entries where {len(prof['work'])} were expected")
        got = sorted((_norm(work.nth(i).locator('[data-automation-id="jobTitle"]').first.input_value()),
                      _norm(work.nth(i).locator('[data-automation-id="company"]').first.input_value()))
                     for i in range(work.count()))
        want = sorted((_norm(j["title"]), _norm(j["company"])) for j in prof["work"])
        if got != want:
            raise Park("My Experience work entries differ from profile.json")
        edu = page.locator(f"{SEL['edu_section']} {SEL['edu_panel']}")
        if edu.count() != len(prof["education"]) or page.locator(f"{SEL['edu_section']} {SEL['panel_delete']}").count() != len(prof["education"]):
            raise Park(f"My Experience has {edu.count()} education entries where {len(prof['education'])} were expected")
        got = sorted((_norm(edu.nth(i).locator('[data-automation-id="formField-school"]').first.evaluate(SHOWN_JS)),
                      _norm(edu.nth(i).locator('[data-automation-id="formField-degree"] button').first.inner_text()))
                     for i in range(edu.count()))
        for school, degrees in ((_norm(e["school"]), {_norm(x) for x in degree_labels(e)}) for e in prof["education"]):
            if not any(school in s and d in degrees for s, d in got):
                raise Park("My Experience education entries differ from profile.json")

    def _add_panel(self, page, section: str, panel_sel: str):
        before = page.locator(f"{section} {panel_sel}").count()
        btn = page.locator(f"{section} {SEL['add']}")      # scoped per alternative: a comma list would escape `section`
        if not btn.count():
            btn = page.locator(f"{section} {SEL['add_text']}")
        if not btn.count():
            raise Park(f"no Add button in {section}")
        btn.first.click(force=True)
        page.wait_for_timeout(800)
        panels = page.locator(f"{section} {panel_sel}")
        if panels.count() != before + 1:
            raise Park(f"could not add an entry in {section}")
        return panels.nth(panels.count() - 1)

    def _typeahead(self, panel, page, container: str, text: str) -> None:
        box = panel.locator(f"{container} input").first
        box.click(force=True)
        box.fill(text)
        page.keyboard.press("Enter")
        page.wait_for_timeout(1500)
        opts = page.locator('[role="option"]')
        texts = [t.strip() for t in opts.all_inner_texts()]
        idx = next((i for i, t in enumerate(texts) if t.casefold() == text.casefold()), None)
        if idx is None:                                   # never substitute "Other": it would misstate the profile
            raise Park(f"'{text}' not offered in {container}")
        opts.nth(idx).click(force=True)
        page.wait_for_timeout(500)

    def _listbox(self, panel, page, container: str, wanted: list) -> None:
        """Pick the first of the acceptable labels (profile order) that this tenant offers, exactly (casefold)."""
        btn = panel.locator(f"{container} button").first
        btn.click(force=True)
        page.wait_for_timeout(700)
        opts = page.locator('[role="option"]')
        texts = [t.strip() for t in opts.all_inner_texts()]
        hit = next(((i, w) for w in wanted for i, t in enumerate(texts) if t.casefold() == w.casefold()), None)
        if hit is None:
            raise Park(f"degree {wanted} not offered (options: {texts[:8]})")
        idx, text = hit
        opts.nth(idx).click(force=True)
        page.wait_for_timeout(300)
        if _norm(btn.inner_text()) != _norm(text):
            raise Park(f"degree dropdown shows '{btn.inner_text().strip()}', expected '{text}'")

    def combobox_value(self, page, f) -> str:
        """Workday dropdown buttons show the chosen value as their own text."""
        return page.locator(f.selector).first.inner_text()

    # ---- navigation ---------------------------------------------------
    def is_final(self, page) -> bool:
        """True only on the Review step AND when the footer button reads exactly 'Submit'."""
        return bool(REVIEW_STEP.search(self.step_name(page))) and page.locator(SEL["submit"]).count() > 0

    def pre_click_check(self, page) -> None:
        """Runs before the submit marker: a Park here is an ordinary park, not an unknown outcome."""
        if not self.is_final(page):
            raise Park("Workday submit requested away from the Review step")
        self._recheck_experience(page)

    def submit(self, page) -> None:
        if not self.is_final(page):     # defensive only: pre_click_check has already checked this
            raise Park("Workday submit requested away from the Review step")
        super().submit(page)

    def confirmed(self, page) -> bool:
        if not super().confirmed(page):
            return False
        return not (page.locator(SEL["next"]).count() and page.locator(SEL["next"]).first.is_visible())

    def next_page(self, page) -> None:
        if "experience" in self.step_name(page).lower():
            self._recheck_experience(page)
        if page.locator(SEL["submit"]).count():
            raise Park("Workday next_page found the Submit button; refusing to treat it as Next")
        if not page.locator(SEL["next"]).count():
            raise Park("Workday next button not found")
        before = self.step_name(page)
        _click(page, SEL["next"])
        deadline = time.monotonic() + self.STEP_TIMEOUT_MS / 1000
        while True:
            page.wait_for_timeout(500)
            errs = self.field_errors(page)
            if errs:
                raise Park(f"Workday validation error after Next on '{before}': {errs[:3]}")
            if self.step_name(page) != before:
                break
            if time.monotonic() >= deadline:
                raise Park(f"Workday did not advance past '{before}' within {self.STEP_TIMEOUT_MS // 1000}s")
        page.wait_for_timeout(500)
        errs = self.field_errors(page)
        if errs:
            raise Park(f"Workday validation error after Next on '{before}': {errs[:3]}")

    def field_errors(self, page) -> list:
        own = [t.strip() for t in page.locator(SEL["error"]).all_inner_texts() if t.strip()]
        return (own + super().field_errors(page))[:10]
