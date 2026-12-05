"""Workday adapter tests.

The two *_signin.html / *_job.html fixture pairs are REAL captures (gevernova, motorolasolutions; sign-in/create-account
page only, nothing typed). The wizard page, My Experience panels and Review step are SYNTHETIC: passing proves the
adapter's logic, not its fit to the real Workday wizard DOM. No test touches the network, Gmail or the Keychain.
"""
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from autopilot.adapters.base import Park
from tests.autopilot.helpers import FIXTURES, requires_playwright
from tests.autopilot.test_vault_gmail import HAS_KEYRING, MemoryKeyringCase

NVIDIA = "https://nvidia.wd5.myworkdayjobs.com/en-US/careers/job/Santa-Clara/Intern_JR1"
HOST = "nvidia.wd5.myworkdayjobs.com"


class Profile(unittest.TestCase):
    def test_placeholders_park(self):
        from autopilot.adapters.workday import load_profile
        p = Path(tempfile.mkdtemp()) / "profile.json"
        p.write_text(json.dumps({"address": {"line1": "<candidate's answer 1>"}, "education": [{"degree": "x"}]}))
        with self.assertRaises(Park):
            load_profile(p)
        p.write_text(json.dumps({"address": {"line1": "1 Main St"}, "education": [{"degree": ""}]}))
        with self.assertRaises(Park):
            load_profile(p)
        for bad in ([], [""], ["Bachelor's Degree", "<degree>"], ["ok", 5], 5, None):
            p.write_text(json.dumps({"address": {"line1": "1 Main St"}, "education": [{"degree": bad}]}))
            with self.assertRaises(Park, msg=repr(bad)):
                load_profile(p)
        p.write_text(json.dumps({"address": {"line1": "1 Main St"}, "education": [{"degree": ["Bachelor's Degree", "BS"]}]}))
        load_profile(p)

    def test_degree_labels(self):
        from autopilot.adapters.workday import degree_labels
        self.assertEqual(degree_labels({"degree": " BS "}), ["BS"])
        self.assertEqual(degree_labels({"degree": ["Bachelor's Degree", "BS"]}), ["Bachelor's Degree", "BS"])
        self.assertEqual(degree_labels({}), [])

    def test_real_profile_loads(self):
        """autopilot/profile.json is gitignored (it holds the home address). Passes before and after it is filled in."""
        from autopilot.adapters.workday import load_profile
        path = Path(__file__).resolve().parents[2] / "autopilot" / "profile.json"
        if not path.exists():
            self.skipTest("autopilot/profile.json not present")
        raw = json.loads(path.read_text())
        self.assertEqual(len(raw["work"]), 3)
        if not raw["address"]["line1"] or any(not e["degree"] for e in raw["education"]):
            with self.assertRaises(Park):
                load_profile(path)
        else:
            self.assertEqual(load_profile(path), raw)


class Tenant(unittest.TestCase):
    def test_tenant_extraction_and_refusal(self):
        from autopilot.adapters.workday import tenant_of
        self.assertEqual(tenant_of(NVIDIA), "nvidia")
        for bad in ("https://wd5.myworkdayjobs.com/x/job/y", "https://www.myworkdayjobs.com/x",
                    "https://example.com/x", "https://wd12.myworkdayjobs.com/x"):
            with self.assertRaises(Park, msg=bad) as cm:
                tenant_of(bad)
            self.assertIn("cannot read Workday tenant", str(cm.exception))

    def test_vault_validate_tenant(self):
        from autopilot import vault
        self.assertEqual(vault.validate_tenant("NVIDIA"), "nvidia")
        for bad in ("wd5", "www", "", "a b"):
            with self.assertRaises(ValueError):
                vault.validate_tenant(bad)

    def test_link_host_rule(self):
        from autopilot.adapters.workday import host_allowed
        self.assertTrue(host_allowed(f"https://{HOST}/verify?t=1", HOST))
        self.assertTrue(host_allowed(f"https://sub.{HOST}/verify", HOST))
        for bad in (f"http://{HOST}/v", f"https://evil.com/{HOST}", f"https://{HOST}.evil.com/v",
                    f"https://user@{HOST}/v", "https://myworkdayjobs.com/v"):
            self.assertFalse(host_allowed(bad, HOST), bad)


class FakeLoc:
    def __init__(self, page, sel):
        self.page, self.sel = page, sel

    @property
    def first(self):
        return self

    def count(self):
        return 1 if self.sel in self.page.present else 0

    def fill(self, v):
        self.page.log.append(("fill", self.sel, v))

    def click(self, **kw):
        self.page.log.append(("click", self.sel))
        hook = self.page.on_click.get(self.sel)
        if hook:
            hook(self.page)

    def set_checked(self, v, **kw):
        self.page.log.append(("check", self.sel))

    def is_checked(self):
        return True

    def evaluate(self, js):
        return self.page.consent

    def all_inner_texts(self):
        from autopilot.adapters.workday import SEL
        if self.sel == '[role="alert"]':
            return list(self.page.alerts)
        return list(self.page.errors) if self.sel == SEL["error"] else []


class FakePage:
    def __init__(self, present, body="Welcome", consent="Yes, I have read and consent to the terms and conditions"):
        self.present, self.body, self.consent = set(present), body, consent
        self.log, self.on_click, self.errors, self.alerts = [], {}, [], []

    def locator(self, sel):
        return FakeLoc(self, sel)

    def wait_for_timeout(self, ms):
        pass

    def inner_text(self, sel):
        return self.body

    def goto(self, url, **kw):
        self.log.append(("goto", url))


def create_page():
    from autopilot.adapters.workday import SEL
    page = FakePage({SEL["email"], SEL["password"], SEL["verify_password"], SEL["create_submit"],
                     SEL["create_checkbox"], SEL["any_checkbox"], SEL["sign_in_link"], SEL["apply"]})
    return page


def signin_page(fail=False):
    from autopilot.adapters.workday import SEL
    page = FakePage({SEL["email"], SEL["password"], SEL["sign_in_submit"], SEL["apply"]})

    def submit(p):
        if fail:
            p.errors = ["The username or password you entered is incorrect."]
        else:
            p.present = {SEL["step"]}
    page.on_click[SEL["sign_in_submit"]] = submit
    return page


@unittest.skipUnless(HAS_KEYRING, "keyring not installed (use autopilot/.venv/bin/python)")
class Accounts_(MemoryKeyringCase):
    def setUp(self):
        super().setUp()
        from autopilot.adapters.workday import Workday
        Workday.reset_run()
        self.addCleanup(Workday.reset_run)
        from autopilot.ledger import Accounts
        self.accounts = Accounts(Path(tempfile.mkdtemp()) / "accounts.csv")
        self.links = []

    def adapter(self, link="VERIFY"):
        from autopilot.adapters.workday import Workday

        def find_link(**kw):
            self.links.append((kw, self.accounts.get("nvidia")))
            return f"https://{HOST}/verify?token=1" if link == "VERIFY" else link
        w = Workday()
        w.blockers = lambda page: []
        w.deps = {"accounts": self.accounts, "find_link": find_link, "profile": {"work": []}, "files": {}}
        return w

    def status(self):
        return (self.accounts.get("nvidia") or {}).get("status")

    # ---- creation ----
    def test_create_order_and_verify_flow(self):
        from autopilot import vault
        from autopilot.adapters.workday import SEL
        page = create_page()
        log_at = []
        real = vault.new_password
        with mock.patch.object(vault, "new_password", lambda t: log_at.append(len(page.log)) or real(t)):
            def submit(p):
                p.body = "Please verify your email address"
            page.on_click[SEL["create_submit"]] = submit

            def signin_link(p):
                p.present -= {SEL["verify_password"], SEL["create_checkbox"], SEL["any_checkbox"]}
                p.present.add(SEL["sign_in_submit"])
            page.on_click[SEL["sign_in_link"]] = signin_link
            page.on_click[SEL["sign_in_submit"]] = lambda p: setattr(p, "present", {SEL["step"]})
            self.adapter().sign_in(page, NVIDIA)
        self.assertEqual(len(log_at), 1)
        self.assertLess(log_at[0], page.log.index(("click", SEL["create_submit"])))
        kw, row_at_poll = self.links[0]
        self.assertEqual(kw["link_host"], HOST)
        self.assertIn("myworkday.com", kw["sender_domains"])
        self.assertIn("otp.workday.com", kw["sender_domains"])
        self.assertEqual(row_at_poll["status"], "pending-verify")       # recorded BEFORE polling Gmail
        self.assertIn(("goto", f"https://{HOST}/verify?token=1"), page.log)
        self.assertEqual(self.status(), "active")
        self.assertIsNotNone(vault.get_password("nvidia"))

    def test_no_link_parks_and_keeps_pending(self):
        from autopilot.adapters.workday import SEL
        page = create_page()
        page.on_click[SEL["create_submit"]] = lambda p: setattr(p, "body", "Please verify your email address")
        with self.assertRaises(Park) as cm:
            self.adapter(link=None).sign_in(page, NVIDIA)
        self.assertIn("verify email", str(cm.exception))
        self.assertEqual(self.status(), "pending-verify")
        self.assertFalse([e for e in page.log if e[0] == "goto"])

    def test_foreign_link_is_not_opened(self):
        from autopilot.adapters.workday import SEL
        page = create_page()
        page.on_click[SEL["create_submit"]] = lambda p: setattr(p, "body", "Please verify your email address")
        with self.assertRaises(Park):
            self.adapter(link="https://evil.example/verify?x=1").sign_in(page, NVIDIA)
        self.assertFalse([e for e in page.log if e[0] == "goto"])
        self.assertEqual(self.status(), "pending-verify")

    def test_create_stuck_on_form_reports_what_the_page_shows(self):
        page = create_page()          # the click changes nothing: still on the create-account form
        page.alerts = ["", "Something went wrong. Please try again."]
        with self.assertRaises(Park) as cm:
            self.adapter().sign_in(page, NVIDIA)
        self.assertIn("(still on the form): Something went wrong. Please try again.", str(cm.exception))
        self.assertEqual(self.status(), "create-unconfirmed")

    def test_unconfirmed_create_is_not_retried(self):
        page = create_page()
        with self.assertRaises(Park):
            self.adapter().sign_in(page, NVIDIA)
        again = create_page()
        with self.assertRaises(Park) as cm:
            self.adapter().sign_in(again, NVIDIA)
        self.assertIn("by hand", str(cm.exception))
        self.assertEqual(again.log, [])
        self.assertEqual(self.links, [])

    def test_email_choice_is_opened(self):
        from autopilot.adapters.workday import SEL, Workday
        page = FakePage({SEL["email_choice"]})
        page.on_click[SEL["email_choice"]] = lambda p: setattr(p, "present", {SEL["email"], SEL["password"]})
        Workday()._choose_email(page)
        self.assertIn(("click", SEL["email_choice"]), page.log)
        page.log.clear()
        Workday()._choose_email(page)                  # the email form is showing: nothing to click
        self.assertEqual(page.log, [])

    def test_non_standard_consent_parks_before_anything_is_stored(self):
        from autopilot import vault
        for text in ("I agree to binding arbitration of all disputes and consent to the terms",
                     "Send me marketing emails", "Yes, I have read and consent to the terms and conditions "
                     "and agree to receive marketing"):
            page = create_page()
            page.consent = text
            with self.assertRaises(Park, msg=text):
                self.adapter().sign_in(page, NVIDIA)
            self.assertIsNone(vault.get_password("nvidia"))
            self.assertIsNone(self.accounts.get("nvidia"))
            self.assertNotIn(("click", "[data-automation-id=\"createAccountSubmitButton\"]"), page.log)

    def test_extra_checkbox_parks(self):
        from autopilot.adapters.workday import SEL
        page = create_page()
        page.present.discard(SEL["create_checkbox"])      # a checkbox exists that is not the known consent box
        with self.assertRaises(Park):
            self.adapter().sign_in(page, NVIDIA)
        self.assertIsNone(self.accounts.get("nvidia"))

    def test_keychain_empty_but_accounts_row_parks_without_creating(self):
        from autopilot import vault
        self.accounts.set("nvidia", NVIDIA, "active")
        page = create_page()
        with self.assertRaises(Park) as cm:
            self.adapter().sign_in(page, NVIDIA)
        self.assertIn("lost password", str(cm.exception))
        self.assertIsNone(vault.get_password("nvidia"))
        self.assertFalse(page.log)

    # ---- sign-in lockout safety ----
    def test_sign_in_success(self):
        from autopilot import vault
        vault.new_password("nvidia")
        self.adapter().sign_in(signin_page(), NVIDIA)
        self.assertEqual(self.status(), "active")

    def test_first_failure_counts_and_never_creates(self):
        from autopilot import vault
        from autopilot.adapters.workday import SEL
        vault.new_password("nvidia")
        before = dict(self.kr.store)
        page = signin_page(fail=True)
        with mock.patch.object(vault, "new_password", side_effect=AssertionError("must not create")):
            with self.assertRaises(Park) as cm:
                self.adapter().sign_in(page, NVIDIA)
        self.assertIn("1 of 2", str(cm.exception))
        self.assertTrue(self.status().startswith("signin-failed-1@"), self.status())
        self.assertEqual(page.log.count(("click", SEL["sign_in_submit"])), 1)
        self.assertEqual(self.kr.store, before)

    def test_second_failure_locks_and_locked_never_attempts(self):
        from autopilot import vault
        from autopilot.adapters.workday import SEL
        vault.new_password("nvidia")
        self.accounts.set("nvidia", NVIDIA, "signin-failed-1")
        with self.assertRaises(Park) as cm:
            self.adapter().sign_in(signin_page(fail=True), NVIDIA)
        self.assertEqual(str(cm.exception), "Workday sign-in failed twice - check the account manually")
        self.assertEqual(self.status(), "locked")
        page = signin_page()
        with self.assertRaises(Park) as cm:
            self.adapter().sign_in(page, NVIDIA)
        self.assertIn("failed twice", str(cm.exception))
        self.assertNotIn(("click", SEL["sign_in_submit"]), page.log)
        self.assertFalse([e for e in page.log if e[0] == "fill"])

    def test_unclear_sign_in_result_parks_without_counting(self):
        from autopilot import vault
        from autopilot.adapters.workday import SEL
        vault.new_password("nvidia")
        page = signin_page()
        page.on_click[SEL["sign_in_submit"]] = lambda p: setattr(p, "present", set())
        with self.assertRaises(Park) as cm:
            self.adapter().sign_in(page, NVIDIA)
        self.assertIn("could not confirm", str(cm.exception))
        self.assertIsNone(self.status())

    def test_at_most_one_attempt_per_run(self):
        from autopilot import vault
        from autopilot.adapters.workday import SEL
        pw = vault.new_password("nvidia")
        w = self.adapter()
        page = signin_page(fail=True)
        with self.assertRaises(Park):
            w._sign_in_with(page, "nvidia", NVIDIA, pw, None)
        with self.assertRaises(Park) as cm:
            w._sign_in_with(page, "nvidia", NVIDIA, pw, "signin-failed-1")
        self.assertIn("already attempted", str(cm.exception))
        self.assertEqual(page.log.count(("click", SEL["sign_in_submit"])), 1)
        self.assertTrue(self.status().startswith("signin-failed-1"))

    def test_two_instances_one_run_give_one_click(self):
        """get_adapter() builds a new instance per posting; the guard is run-scoped, not per instance."""
        from autopilot import vault
        from autopilot.adapters.workday import SEL
        from autopilot.ledger import Accounts
        vault.new_password("nvidia")
        p1, p2 = signin_page(fail=True), signin_page(fail=True)
        with self.assertRaises(Park):
            self.adapter().sign_in(p1, NVIDIA)
        second = self.adapter()
        second.deps["accounts"] = Accounts(Path(tempfile.mkdtemp()) / "other.csv")   # no durable record: class guard only
        with self.assertRaises(Park) as cm:
            second.sign_in(p2, NVIDIA)
        self.assertIn("already attempted", str(cm.exception))
        clicks = p1.log.count(("click", SEL["sign_in_submit"])) + p2.log.count(("click", SEL["sign_in_submit"]))
        self.assertEqual(clicks, 1)
        # and with the shared record, the durable guard stops it too
        p3 = signin_page(fail=True)
        from autopilot.adapters.workday import Workday
        Workday.reset_run()
        with self.assertRaises(Park) as cm:
            self.adapter().sign_in(p3, NVIDIA)
        self.assertIn("already failed today", str(cm.exception))
        self.assertNotIn(("click", SEL["sign_in_submit"]), p3.log)

    def test_failed_today_parks_without_click_and_yesterday_allows_one(self):
        from datetime import date, timedelta
        from autopilot import vault
        from autopilot.adapters.workday import SEL
        vault.new_password("nvidia")
        self.accounts.set("nvidia", NVIDIA, f"signin-failed-1@{date.today().isoformat()}")
        page = signin_page()
        with self.assertRaises(Park) as cm:
            self.adapter().sign_in(page, NVIDIA)
        self.assertIn("already failed today", str(cm.exception))
        self.assertFalse([e for e in page.log if e[0] in ("click", "fill")])
        yday = (date.today() - timedelta(days=1)).isoformat()
        self.accounts.set("nvidia", NVIDIA, f"signin-failed-1@{yday}")
        page = signin_page()
        self.adapter().sign_in(page, NVIDIA)
        self.assertEqual(page.log.count(("click", SEL["sign_in_submit"])), 1)
        self.assertEqual(self.status(), "active")
        # a failure on that one attempt locks the account
        from autopilot.adapters.workday import Workday
        Workday.reset_run()
        self.accounts.set("nvidia", NVIDIA, f"signin-failed-1@{yday}")
        with self.assertRaises(Park):
            self.adapter().sign_in(signin_page(fail=True), NVIDIA)
        self.assertEqual(self.status(), "locked")

    # ---- pending-verify resume ----
    def test_pending_verify_resume_verifies_then_signs_in_once(self):
        from autopilot import vault
        from autopilot.adapters.workday import SEL
        vault.new_password("nvidia")
        self.accounts.set("nvidia", NVIDIA, "pending-verify")
        page = signin_page()
        self.adapter().sign_in(page, NVIDIA)
        kw, row_at_poll = self.links[0]
        self.assertEqual(kw["link_host"], HOST)
        self.assertEqual(row_at_poll["status"], "pending-verify")
        self.assertIn(("goto", f"https://{HOST}/verify?token=1"), page.log)
        self.assertEqual(page.log.count(("click", SEL["sign_in_submit"])), 1)
        self.assertEqual(self.status(), "active")

    def test_pending_verify_resume_without_link_parks_and_stays_pending(self):
        from autopilot import vault
        from autopilot.adapters.workday import SEL
        vault.new_password("nvidia")
        self.accounts.set("nvidia", NVIDIA, "pending-verify")
        page = signin_page()
        with self.assertRaises(Park) as cm:
            self.adapter(link=None).sign_in(page, NVIDIA)
        self.assertIn("verify email", str(cm.exception))
        self.assertEqual(self.status(), "pending-verify")
        self.assertNotIn(("click", SEL["sign_in_submit"]), page.log)

    def test_account_already_exists_parks_with_keychain_instruction(self):
        from autopilot.adapters.workday import SEL
        page = create_page()
        page.on_click[SEL["create_submit"]] = lambda p: setattr(p, "errors", ["An account already exists with this email."])
        with self.assertRaises(Park) as cm:
            self.adapter().sign_in(page, NVIDIA)
        msg = str(cm.exception)
        self.assertIn("autopilot-workday-nvidia", msg)
        self.assertIn("Delete or replace", msg)
        self.assertEqual(self.status(), "exists-manual")

    def test_exists_manual_parks_without_signing_in_until_the_user_changes_it(self):
        from autopilot import vault
        from autopilot.adapters.workday import SEL
        vault.new_password("nvidia")                       # the generated password that does not fit the account
        self.accounts.set("nvidia", NVIDIA, "exists-manual")
        before = dict(self.kr.store)
        page = signin_page()
        with self.assertRaises(Park) as cm:
            self.adapter().sign_in(page, NVIDIA)
        msg = str(cm.exception)
        self.assertIn("autopilot-workday-nvidia", msg)
        self.assertIn("accounts.csv", msg)
        self.assertFalse(page.log)                         # no click, no fill: no lockout risk
        self.assertEqual(self.status(), "exists-manual")
        self.assertEqual(self.kr.store, before)
        self.accounts.set("nvidia", NVIDIA, "active")      # the user stored the real password and cleared the flag
        page = signin_page()
        self.adapter().sign_in(page, NVIDIA)
        self.assertEqual(page.log.count(("click", SEL["sign_in_submit"])), 1)
        self.assertEqual(self.status(), "active")

    def test_password_only_typed_into_password_fields_and_never_in_messages(self):
        from autopilot import vault
        from autopilot.adapters.workday import SEL
        messages = []

        def run(page, adapter):
            try:
                adapter.sign_in(page, NVIDIA)
            except Park as e:
                messages.append(str(e))
        page = create_page()
        page.on_click[SEL["create_submit"]] = lambda p: setattr(p, "errors", ["An account already exists with this email."])
        run(page, self.adapter())
        pw = vault.get_password("nvidia")
        self.assertTrue(pw)
        from autopilot.adapters.workday import Workday
        Workday.reset_run()
        fail = signin_page(fail=True)
        run(fail, self.adapter())
        typed = [(sel, v) for pg in (page, fail) for (kind, sel, v) in (e for e in pg.log if e[0] == "fill")]
        self.assertTrue([1 for sel, v in typed if v == pw])
        for sel, v in typed:
            if v == pw:
                self.assertIn(sel, (SEL["password"], SEL["verify_password"]))
            else:
                self.assertEqual((sel, v), (SEL["email"], "alex.rivera@example.com"))
        self.assertTrue(messages)
        for m in messages:
            self.assertNotIn(pw, m)

    def test_unreadable_tenant_parks_before_keychain(self):
        w = self.adapter()
        with mock.patch("autopilot.adapters.workday.vault.get_password", side_effect=AssertionError):
            with self.assertRaises(Park):
                w.sign_in(create_page(), "https://wd5.myworkdayjobs.com/x/job/y")

    def test_incomplete_profile_parks(self):
        w = self.adapter()
        w.deps["profile"] = None
        with self.assertRaises(Park):
            w.sign_in(create_page(), NVIDIA)
        self.assertIsNone(self.accounts.get("nvidia"))


class PwCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from playwright.sync_api import sync_playwright
        cls.pw = sync_playwright().start()
        cls.browser = cls.pw.chromium.launch(headless=True)

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.pw.stop()

    def page_with(self, html: str, url="https://test.invalid/page"):
        """Hermetic: fulfill only `url`, abort everything else."""
        page = self.browser.new_page()

        def handler(route):
            if route.request.url == url:
                route.fulfill(body=html, content_type="text/html")
            else:
                route.abort()
        page.route("**/*", handler)
        page.goto(url)
        return page


WIZARD = """<!doctype html><html><body>
<div data-automation-id="progressBar"><div data-automation-id="progressBarActiveStep" id="step">My Information</div></div>
<div id="errs"></div>
<button data-automation-id="pageFooterNextButton" id="nb">Save and Continue</button>
<script>
const MODE = '__MODE__';
document.getElementById('nb').onclick = () => {
  const s = document.getElementById('step');
  if (MODE === 'advance') s.textContent = 'My Experience';
  if (MODE === 'review') { s.textContent = 'Review'; document.getElementById('nb').textContent = 'Submit'; }
  if (MODE === 'invalid') document.getElementById('errs').innerHTML = '<div data-automation-id="errorMessage">Error: The field First Name is required</div>';
};
</script></body></html>"""


@requires_playwright
class Wizard(PwCase):
    def adapter(self):
        from autopilot.adapters.workday import Workday
        w = Workday()
        w.STEP_TIMEOUT_MS = 1500
        return w

    def test_synthetic_page(self):
        page = self.page_with((FIXTURES / "workday_synthetic.html").read_text())
        w = self.adapter()
        form = w.dump(page, 0)
        by = {f.key: f for f in form.fields}
        self.assertEqual((by["fn"].label, by["fn"].required), ("First Name", True))
        self.assertEqual((by["country"].kind, by["country"].label, by["country"].required), ("combobox", "Country", True))
        self.assertEqual(by["country"].options, ["United States of America", "Canada"])
        self.assertEqual((by["prev"].label, by["prev"].required), ("Have you previously worked for us?", True))
        self.assertEqual(w.step_name(page), "My Information")
        self.assertFalse(w.is_final(page))
        page.close()

    def test_save_and_continue_is_never_submit(self):
        page = self.page_with(WIZARD.replace("__MODE__", "advance"))
        w = self.adapter()
        self.assertFalse(w.is_final(page))
        with self.assertRaises(Park):
            w.pre_click_check(page)             # the pipeline's check before the submit marker
        with self.assertRaises(Park):
            w.submit(page)                      # and the defensive one inside submit
        page.close()

    def test_submit_text_off_review_step_is_not_final(self):
        page = self.page_with(WIZARD.replace("__MODE__", "advance"))
        page.evaluate("() => document.getElementById('nb').textContent = 'Submit'")
        w = self.adapter()
        self.assertFalse(w.is_final(page))
        with self.assertRaises(Park):
            w.next_page(page)                   # next_page refuses to click a Submit button
        page.close()

    def test_final_only_on_review_with_submit(self):
        page = self.page_with(WIZARD.replace("__MODE__", "review"))
        w = self.adapter()
        w.next_page(page)                       # advances to Review (the stub also relabels the button)
        self.assertEqual(w.step_name(page), "Review")
        self.assertTrue(w.is_final(page))
        page.evaluate("() => document.getElementById('nb').textContent = 'Save and Continue'")
        self.assertFalse(w.is_final(page))
        page.close()

    def test_next_advances(self):
        page = self.page_with(WIZARD.replace("__MODE__", "advance"))
        w = self.adapter()
        w.next_page(page)
        self.assertEqual(w.step_name(page), "My Experience")
        page.close()

    def test_next_parks_on_validation_error(self):
        page = self.page_with(WIZARD.replace("__MODE__", "invalid"))
        with self.assertRaises(Park) as cm:
            self.adapter().next_page(page)
        self.assertIn("validation", str(cm.exception))
        page.close()

    def test_next_parks_when_step_does_not_advance(self):
        page = self.page_with(WIZARD.replace("__MODE__", "stuck"))
        with self.assertRaises(Park) as cm:
            self.adapter().next_page(page)
        self.assertIn("did not advance", str(cm.exception))
        page.close()

    def test_confirmation_needs_text_and_gone_controls(self):
        w = self.adapter()
        page = self.page_with("<html><body><p>Your application has been submitted.</p></body></html>")
        self.assertTrue(w.confirmed(page))
        page.close()
        # banner text while the wizard's Next control is still showing: not a confirmation
        page = self.page_with("<html><body><p>Your application has been submitted.</p>"
                              '<button data-automation-id="pageFooterNextButton">Save and Continue</button></body></html>')
        self.assertFalse(w.confirmed(page))
        page.close()
        # "Congratulations" alone is too broad
        page = self.page_with("<html><body><h1>Congratulations on your progress!</h1></body></html>")
        self.assertFalse(w.confirmed(page))
        page.close()
        # and a still-visible Submit with confirmation wording
        page = self.page_with("<html><body><p>Thank you for applying soon</p>"
                              '<button data-automation-id="pageFooterNextButton">Submit</button></body></html>')
        self.assertFalse(w.confirmed(page))
        page.close()


EXPERIENCE = """<!doctype html><html><body>
<div data-automation-id="progressBar"><div data-automation-id="progressBarActiveStep">My Experience</div></div>
<input type="file" data-automation-id="file-upload-input-ref">
<section aria-labelledby="Work-Experience-section"><h3 id="Work-Experience-section">Work Experience</h3>
  <div id="wlist">__PARSED_WORK__</div><button data-automation-id="Add" id="addw">Add</button></section>
<section aria-labelledby="Education-section"><h3 id="Education-section">Education</h3>
  <div id="elist">__PARSED_EDU__</div><button data-automation-id="Add" id="adde">Add</button></section>
<ul role="listbox" id="opts" hidden></ul>
<script>
const LOSE = '__LOSE__';  // 'title' : the title input discards typing
let n = 0;
const del = '<button data-automation-id="panel-set-delete-button" onclick="this.closest(\\'[data-automation-id^=workExperience-],[data-automation-id^=education-]\\').remove()">Delete</button>';
const dates = id => `<div data-automation-id="${id}"><div role="spinbutton" tabindex="0" style="display:inline-block;min-width:30px;min-height:20px" data-automation-id="dateSectionMonth-input"></div><div role="spinbutton" tabindex="0" style="display:inline-block;min-width:30px;min-height:20px" data-automation-id="dateSectionYear-input"></div></div>`;
document.getElementById('addw').onclick = () => { n++;
  document.getElementById('wlist').insertAdjacentHTML('beforeend', `<div data-automation-id="workExperience-${n}">
   <input data-automation-id="jobTitle"><input data-automation-id="company"><input data-automation-id="location">
   ${dates('formField-startDate')}${dates('formField-endDate')}
   <input type="checkbox" data-automation-id="currentlyWorkHere"><textarea data-automation-id="description"></textarea>${del}</div>`);
  if (LOSE === 'title') { const t = document.querySelector(`[data-automation-id="workExperience-${n}"] [data-automation-id=jobTitle]`); t.oninput = () => { t.value = 'Wrong'; }; } };
document.getElementById('adde').onclick = () => { n++;
  document.getElementById('elist').insertAdjacentHTML('beforeend', `<div data-automation-id="education-${n}">
   <div data-automation-id="formField-school"><input></div>
   <div data-automation-id="formField-degree"><button aria-haspopup="listbox">Select One</button></div>
   <div data-automation-id="formField-fieldOfStudy"><input></div>
   ${dates('formField-firstYearAttended')}${dates('formField-lastYearAttended')}${del}</div>`); };
document.addEventListener('keydown', e => { if (/^\\d$/.test(e.key) && e.target.getAttribute('role') === 'spinbutton') e.target.textContent += e.key; });
const opts = document.getElementById('opts');
function offer(list, onpick) { opts.innerHTML = list.map(t => `<li role="option">${t}</li>`).join(''); opts.hidden = false;
  [...opts.children].forEach(li => li.onclick = () => { onpick(li.textContent); opts.hidden = true; }); }
document.addEventListener('click', e => {
  const b = e.target.closest('[data-automation-id=formField-degree] button');
  if (b) offer(['Associate of Science', 'No Degree'], v => { b.textContent = v; });
});
document.addEventListener('keydown', e => {
  const i = e.target.closest('[data-automation-id=formField-school] input, [data-automation-id=formField-fieldOfStudy] input');
  if (i && e.key === 'Enter') offer(['Example Community College', 'State University-Main Campus', 'Electrical Engineering'],
    v => { if (v.toLowerCase().includes(i.value.toLowerCase().slice(0, 5))) { i.value = v; } });
});
</script></body></html>"""
PARSED_WORK = ('<div data-automation-id="workExperience-90"><input data-automation-id="jobTitle" value="Invented Job">'
               '<input data-automation-id="company" value="Fake Corp">'
               '<button data-automation-id="panel-set-delete-button" onclick="this.parentElement.remove()">Delete</button></div>')
PARSED_EDU = ('<div data-automation-id="education-91"><div data-automation-id="formField-school">Imaginary U</div>'
              '<button data-automation-id="panel-set-delete-button" onclick="this.parentElement.remove()">Delete</button></div>')
PROFILE = {
    "work": [{"title": "Hardware Engineering Intern", "company": "Acme Devices", "location": "Springfield, NJ",
              "start": "06/2025", "end": None, "description": "d1"},
             {"title": "Robotics Engineering Intern", "company": "Beta Fabrication", "location": "Springfield, NY",
              "start": "06/2023", "end": "08/2023", "description": "d3"}],
    "education": [{"school": "Example Community College", "degree": "Associate of Science", "field": "Electrical Engineering",
                   "from_year": "2026", "to_year": "2028"}]}


@requires_playwright
class MyExperience(PwCase):
    def run_rebuild(self, parsed=True, lose="", profile=None):
        from autopilot.adapters.workday import Workday
        html = (EXPERIENCE.replace("__PARSED_WORK__", PARSED_WORK if parsed else "")
                .replace("__PARSED_EDU__", PARSED_EDU if parsed else "").replace("__LOSE__", lose))
        page = self.page_with(html)
        w = Workday()
        w.deps = {"profile": profile or PROFILE, "files": {"@cv": str(FIXTURES / "workday_synthetic.html")}}
        try:
            w._rebuild_experience(page)
            return page, w
        except Exception:
            page.close()
            raise

    def titles(self, page):
        return sorted(page.locator('[data-automation-id="jobTitle"]').evaluate_all("els => els.map(e => e.value)"))

    def test_parsed_entries_are_replaced_by_profile(self):
        page, w = self.run_rebuild(parsed=True)
        self.assertEqual(self.titles(page), sorted(j["title"] for j in PROFILE["work"]))
        self.assertEqual(page.locator('[data-automation-id="company"]').evaluate_all("els => els.map(e => e.value)"),
                         [j["company"] for j in PROFILE["work"]])
        self.assertNotIn("Imaginary", page.inner_text("body"))
        self.assertEqual(page.locator('[data-automation-id^="education-"]').count(), 1)
        self.assertEqual(page.locator('[data-automation-id="formField-degree"] button').inner_text(), "Associate of Science")
        self.assertEqual(page.locator("[data-autopilot-skip]").count(), 3)
        page.close()

    def test_degree_picks_first_offered_equivalent_label(self):
        prof = {**PROFILE, "education": [{**PROFILE["education"][0], "degree": ["Bachelor of Science", "Associate of Science"]}]}
        page, w = self.run_rebuild(parsed=False, profile=prof)
        self.assertEqual(page.locator('[data-automation-id="formField-degree"] button').inner_text(), "Associate of Science")
        w._verify_experience(page, prof)
        page.close()

    def test_degree_with_no_offered_label_parks(self):
        prof = {**PROFILE, "education": [{**PROFILE["education"][0], "degree": ["Bachelor of Science", "BS"]}]}
        with self.assertRaisesRegex(Park, "not offered"):
            self.run_rebuild(parsed=False, profile=prof)

    def test_typed_value_that_does_not_stick_parks(self):
        with self.assertRaises(Park):
            self.run_rebuild(parsed=False, lose="title")

    def test_undeletable_parsed_entry_parks(self):
        from autopilot.adapters.workday import Workday
        stuck = PARSED_WORK.replace(' onclick="this.parentElement.remove()"', "")
        html = (EXPERIENCE.replace("__PARSED_WORK__", stuck).replace("__PARSED_EDU__", "").replace("__LOSE__", ""))
        page = self.page_with(html)
        w = Workday()
        w.deps = {"profile": PROFILE, "files": {"@cv": str(FIXTURES / "workday_synthetic.html")}}
        with self.assertRaises(Park):
            w._rebuild_experience(page)
        page.close()

    def test_readback_catches_extra_or_changed_entries(self):
        page, w = self.run_rebuild(parsed=False)
        w._verify_experience(page, PROFILE)                           # matches
        page.evaluate("() => document.querySelector('[data-automation-id=jobTitle]').value = 'Tampered'")
        with self.assertRaises(Park):
            w._verify_experience(page, PROFILE)
        page.evaluate("() => document.querySelector('[data-automation-id=jobTitle]').value = 'Hardware Engineering Intern'")
        page.evaluate("() => document.getElementById('elist').insertAdjacentHTML('beforeend', "
                      "'<div data-automation-id=\"education-99\"><div data-automation-id=\"formField-school\">X</div>"
                      "<div data-automation-id=\"formField-degree\"><button>y</button></div>"
                      "<button data-automation-id=\"panel-set-delete-button\">d</button></div>')")
        with self.assertRaises(Park):
            w._verify_experience(page, PROFILE)
        page.close()

    def test_panel_appearing_after_rebuild_parks_next_page(self):
        page, w = self.run_rebuild(parsed=False)
        w.STEP_TIMEOUT_MS = 500
        self.assertEqual(w.step_name(page), "My Experience")
        page.evaluate("() => document.getElementById('wlist').insertAdjacentHTML('beforeend', "
                      "'<div data-automation-id=\"workExperience-77\"><input data-automation-id=\"jobTitle\" value=\"Late Parse\">"
                      "<input data-automation-id=\"company\" value=\"Ghost\">"
                      "<button data-automation-id=\"panel-set-delete-button\">d</button></div>')")
        with self.assertRaises(Park) as cm:
            w.next_page(page)
        self.assertIn("My Experience", str(cm.exception))
        page.close()

    def test_panel_appearing_after_rebuild_parks_pre_click_check(self):
        page, w = self.run_rebuild(parsed=False)
        w.is_final = lambda p: True             # stand-in for the Review step: only the recheck is under test
        w.pre_click_check(page)                 # the rebuilt panels match: no Park
        page.evaluate("() => document.getElementById('wlist').insertAdjacentHTML('beforeend', "
                      "'<div data-automation-id=\"workExperience-78\"><input data-automation-id=\"jobTitle\" value=\"Late Parse\">"
                      "<input data-automation-id=\"company\" value=\"Ghost\">"
                      "<button data-automation-id=\"panel-set-delete-button\">d</button></div>')")
        with self.assertRaises(Park) as cm:
            w.pre_click_check(page)
        self.assertIn("My Experience", str(cm.exception))
        page.close()

    def test_duplicate_section_match_parks(self):
        from autopilot.adapters.workday import Workday
        html = (EXPERIENCE.replace("__PARSED_WORK__", "").replace("__PARSED_EDU__", "").replace("__LOSE__", "")
                .replace("</body>", '<section aria-labelledby="Education-again"><h3>Education</h3></section></body>'))
        page = self.page_with(html)
        w = Workday()
        w.deps = {"profile": PROFILE, "files": {"@cv": str(FIXTURES / "workday_synthetic.html")}}
        with self.assertRaises(Park):
            w._rebuild_experience(page)
        page.close()

    def test_school_not_offered_parks_instead_of_other(self):
        prof = json.loads(json.dumps(PROFILE))
        prof["education"][0]["school"] = "Nowhere State"
        with self.assertRaises(Park):
            self.run_rebuild(parsed=False, profile=prof)


@requires_playwright
class RealFixtures(PwCase):
    def test_real_fixtures_match_selectors(self):
        from autopilot.adapters.workday import SEL
        jobs = sorted(FIXTURES.glob("workday_*_job.html"))
        signins = sorted(FIXTURES.glob("workday_*_signin.html"))
        self.assertGreaterEqual(len(jobs), 2)
        self.assertGreaterEqual(len(signins), 2)
        for f in jobs:
            page = self.page_with(f.read_text())
            self.assertGreater(page.locator(SEL["apply"]).count(), 0, f.name)
            page.close()
        for f in signins:
            page = self.page_with(f.read_text())
            self.assertGreater(page.locator(SEL["email"]).count(), 0, f.name)
            self.assertGreater(page.locator(SEL["password"]).count(), 0, f.name)
            self.assertGreater(page.locator(SEL["verify_password"]).count(), 0, f.name)
            self.assertGreater(page.locator(SEL["create_submit"]).count(), 0, f.name)
            self.assertGreater(page.locator(SEL["sign_in_link"]).count(), 0, f.name)
            page.close()

    def test_real_consent_checkbox_is_the_standard_one(self):
        from autopilot.adapters.workday import CONSENT_DENY, CONSENT_JS, CONSENT_OK, SEL
        page = self.page_with((FIXTURES / "workday_motorolasolutions_signin.html").read_text())
        text = page.locator(SEL["create_checkbox"]).first.evaluate(CONSENT_JS)
        self.assertTrue(CONSENT_OK.search(text), text)
        self.assertFalse(CONSENT_DENY.search(text), text)
        self.assertEqual(page.locator(SEL["any_checkbox"]).count(), 1)
        page.close()

    def test_late_rendering_account_form_is_waited_for(self):
        # amat (2026-10-15): the sign-in / create-account form appeared more than 4 s after "Apply Manually".
        from autopilot.adapters.workday import SEL, Workday
        html = ('<a data-automation-id="adventureButton" href="#" onclick="setTimeout(() => { document.body.innerHTML ='
                ' \'<input data-automation-id=email><input data-automation-id=password>\'; }, 4000); return false;">'
                'Apply</a>')
        page = self.page_with(html)
        Workday()._enter_apply_flow(page)
        self.assertEqual(page.locator(SEL["email"]).count(), 1)
        page.close()

    def test_real_page_is_not_a_blocker(self):
        from autopilot.adapters.workday import Workday
        for f in sorted(FIXTURES.glob("workday_*_signin.html")):
            page = self.page_with(f.read_text())
            self.assertEqual(Workday().blockers(page), [], f.name)
            page.close()


if __name__ == "__main__":
    unittest.main()
