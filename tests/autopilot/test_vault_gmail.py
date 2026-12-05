import base64
import importlib.util
import string
import unittest
from datetime import datetime
from unittest import mock

try:
    import keyring
    from keyring.backend import KeyringBackend
    HAS_KEYRING = True
except ImportError:
    HAS_KEYRING = False

HAS_GOOGLE = HAS_KEYRING and all(importlib.util.find_spec(m) for m in
                                 ("google.oauth2", "googleapiclient", "google_auth_oauthlib"))

if HAS_KEYRING:
    class MemoryKeyring(KeyringBackend):
        priority = 1

        def __init__(self):
            super().__init__()
            self.store = {}

        def get_password(self, service, user):
            return self.store.get((service, user))

        def set_password(self, service, user, pw):
            self.store[(service, user)] = pw

        def delete_password(self, service, user):
            self.store.pop((service, user), None)


class MemoryKeyringCase(unittest.TestCase):
    """Installs an in-memory keyring so nothing ever touches the real Keychain."""

    def setUp(self):
        self.prev = keyring.get_keyring()
        self.addCleanup(keyring.set_keyring, self.prev)
        self.kr = MemoryKeyring()
        keyring.set_keyring(self.kr)


@unittest.skipUnless(HAS_KEYRING, "keyring not installed (use autopilot/.venv/bin/python)")
class Vault(MemoryKeyringCase):
    def test_backend_is_not_the_macos_keychain(self):
        active = keyring.get_keyring()
        self.assertIs(active, self.kr)
        self.assertNotIn("macos", type(active).__module__.lower())
        try:
            from keyring.backends.macOS import Keyring as MacKeyring
        except Exception:
            return
        self.assertNotIsInstance(active, MacKeyring)

    def test_new_password_is_stored_and_strong(self):
        from autopilot import vault
        self.assertIsNone(vault.get_password("nvidia"))
        pw = vault.new_password("nvidia")
        self.assertEqual(vault.get_password("nvidia"), pw)
        self.assertIn(("autopilot-workday-nvidia", "alex.rivera@example.com"), self.kr.store)

    def test_password_classes_over_many_generations(self):
        from autopilot import vault
        safe = set(string.ascii_letters + string.digits + "!@#$%^&*-_=+")
        for i in range(200):
            pw = vault.new_password(f"tenant{i}")
            self.assertGreaterEqual(len(pw), 16)
            self.assertTrue(set(pw) <= safe, pw)
            for chars in (string.ascii_lowercase, string.ascii_uppercase, string.digits, "!@#$%^&*-_=+"):
                self.assertTrue(any(c in chars for c in pw))

    def test_new_password_refuses_overwrite(self):
        from autopilot import vault
        first = vault.new_password("nvidia")
        with self.assertRaisesRegex(ValueError, "password already exists for nvidia"):
            vault.new_password("nvidia")
        self.assertEqual(vault.get_password("nvidia"), first)

    def test_tenant_is_lowercased(self):
        from autopilot import vault
        pw = vault.new_password("NVIDIA")
        self.assertEqual(vault.get_password("nvidia"), pw)

    def test_invalid_tenants_rejected(self):
        from autopilot import vault
        bad = ["wd1", "wd5", "wd12", "WD3", "www", "", "a", "-x", "a b", "a/b", "a.b", "x" * 64, "ab\n", None]
        for t in bad:
            with self.assertRaises(ValueError, msg=repr(t)):
                vault.new_password(t)
            with self.assertRaises(ValueError, msg=repr(t)):
                vault.get_password(t)
        self.assertEqual(self.kr.store, {})
        vault.new_password("wd13")      # only wd1-wd12 are data-center labels
        vault.new_password("wdx")

    def test_gmail_token(self):
        from autopilot import vault
        vault.set_gmail_token('{"token": "t"}')
        self.assertEqual(vault.get_gmail_token(), '{"token": "t"}')


SINCE = datetime(2026, 10, 15, 9, 0)
SINCE_MS = int(SINCE.timestamp() * 1000)


def _msg(html: str, sender="no-reply@myworkday.com", date_ms=SINCE_MS + 60000, mime="text/html") -> dict:
    data = base64.urlsafe_b64encode(html.encode()).decode()
    return {"internalDate": str(date_ms),
            "payload": {"mimeType": "multipart/alternative",
                        "headers": [{"name": "From", "value": f"Workday <{sender}>"}],
                        "parts": [{"mimeType": mime, "body": {"data": data}}]}}


class FakeGmail:
    def __init__(self, batches):
        self.batches, self.calls, self.queries = list(batches), 0, []

    def users(self):
        return self

    def messages(self):
        return self

    def list(self, userId, q):
        self.queries.append(q)
        msgs = self.batches[min(self.calls, len(self.batches) - 1)]
        self.calls += 1
        self._msgs = msgs
        return _Exec({"messages": [{"id": str(i)} for i in range(len(msgs))]})

    def get(self, userId, id, format):
        return _Exec(self._msgs[int(id)])


class _Exec:
    def __init__(self, v):
        self.v = v

    def execute(self):
        return self.v


HOST = "nvidia.wd5.myworkdayjobs.com"
GOOD = f"https://{HOST}/NVIDIAExternalCareerSite/activate/abc123"


@unittest.skipUnless(HAS_KEYRING, "keyring not installed (use autopilot/.venv/bin/python)")
class Gmail(unittest.TestCase):
    def find(self, svc, **kw):
        from autopilot.gmail import find_verification_link
        t = [0.0]

        def clock():
            return t[0]

        def sleep(s):
            t[0] += s
        return find_verification_link(["myworkday.com"], SINCE, HOST,
                                      service=svc, timeout=60, interval=15, sleep=sleep, clock=clock, **kw)

    def test_scope_is_readonly_only(self):
        from autopilot import gmail
        self.assertEqual(gmail.SCOPES, ["https://www.googleapis.com/auth/gmail.readonly"])

    def test_returns_link_on_tenant_host_only(self):
        svc = FakeGmail([[_msg(f'<a href="https://evil.example/verify?x=1">x</a> <a href="{GOOD}">Verify</a>')]])
        self.assertEqual(self.find(svc), GOOD)
        self.assertIn("from:myworkday.com", svc.queries[0])
        self.assertIn("after:", svc.queries[0])

    def test_polls_until_mail_arrives(self):
        good = f"https://{HOST}/x/verify/1"
        svc = FakeGmail([[], [], [_msg(f"Click {good} to verify", mime="text/plain")]])
        self.assertEqual(self.find(svc), good)
        self.assertEqual(svc.calls, 3)

    def test_api_error_is_an_empty_poll(self):
        good = f"https://{HOST}/x/verify/2"

        class Flaky(FakeGmail):
            def list(self, userId, q):
                if self.calls == 0:
                    self.calls += 1
                    raise RuntimeError("HttpError 503")
                return super().list(userId, q)
        svc = Flaky([[], [_msg(f"Click {good}", mime="text/plain")]])
        self.assertEqual(self.find(svc), good)

    def test_persistent_api_error_returns_none(self):
        class Down(FakeGmail):
            def list(self, userId, q):
                raise RuntimeError("HttpError 500")
        self.assertIsNone(self.find(Down([[]])))

    def test_bad_message_does_not_hide_a_later_good_one(self):
        good = f"https://{HOST}/x/verify/3"

        class OneBad(FakeGmail):
            def get(self, userId, id, format):
                if id == "0":
                    raise ValueError("bad base64")
                return super().get(userId, id, format)
        svc = OneBad([[_msg("ignored"), _msg(f"Click {good}", mime="text/plain")]])
        self.assertEqual(self.find(svc), good)

    def test_sender_domains_must_be_plain_hostnames(self):
        from autopilot.gmail import find_verification_link
        svc = FakeGmail([[_msg(f'<a href="{GOOD}">Verify</a>')]])
        for bad in ([], ["myworkday.com OR from:evil.com"], ["myworkday.com", "x y"], [""], [None]):
            self.assertIsNone(find_verification_link(bad, SINCE, HOST, service=svc, timeout=0), bad)
        self.assertEqual(svc.calls, 0)

    def test_times_out(self):
        self.assertIsNone(self.find(FakeGmail([[_msg("https://other.example/verify")]])))

    def test_lookalike_hosts_and_http_rejected(self):
        links = ["https://myworkday.com.evil.com/verify/1",
                 "https://evilmyworkday.com/verify/1",
                 "https://evil.com/verify?r=nvidia.wd5.myworkdayjobs.com",
                 f"https://{HOST}.evil.com/verify/1",
                 f"https://evil{HOST}/verify/1",
                 f"https://{HOST}@evil.com/verify/1",
                 f"https://evil.com@{HOST}/verify/1",
                 f"http://{HOST}/verify/1"]
        body = " ".join(f'<a href="{u}">v</a>' for u in links)
        self.assertIsNone(self.find(FakeGmail([[_msg(body)]])))

    def test_subdomain_of_link_host_accepted(self):
        url = f"https://sub.{HOST}/verify/1"
        self.assertEqual(self.find(FakeGmail([[_msg(f'<a href="{url}">v</a>')]])), url)

    def test_old_message_ignored(self):
        old = _msg(f'<a href="{GOOD}">v</a>', date_ms=SINCE_MS - 1000)
        self.assertIsNone(self.find(FakeGmail([[old]])))

    def test_wrong_sender_ignored(self):
        for sender in ("x@evilmyworkday.com", "x@myworkday.com.evil.com", "x@evil.com"):
            self.assertIsNone(self.find(FakeGmail([[_msg(f'<a href="{GOOD}">v</a>', sender=sender)]])), sender)

    def test_subdomain_sender_accepted(self):
        svc = FakeGmail([[_msg(f'<a href="{GOOD}">v</a>', sender="no-reply@mail.myworkday.com")]])
        self.assertEqual(self.find(svc), GOOD)

    def test_html_amp_unescaped(self):
        url = f"https://{HOST}/verify?a=1&b=2"
        svc = FakeGmail([[_msg(f'<a href="{url.replace("&", "&amp;")}">v</a>')]])
        self.assertEqual(self.find(svc), url)


@unittest.skipUnless(HAS_GOOGLE, "keyring/google libs not installed (use autopilot/.venv/bin/python)")
class GmailCredentials(MemoryKeyringCase):
    def call(self):
        from autopilot.gmail import find_verification_link
        return find_verification_link(["myworkday.com"], SINCE, HOST, timeout=0, interval=1,
                                      sleep=lambda s: None)

    def test_no_token_returns_none(self):
        self.assertIsNone(self.call())

    def test_refresh_failure_returns_none(self):
        from autopilot import vault
        vault.set_gmail_token('{"token": "old", "refresh_token": "r"}')
        creds = mock.Mock(valid=False, refresh_token="r")
        creds.refresh.side_effect = RuntimeError("revoked")
        with mock.patch("google.oauth2.credentials.Credentials.from_authorized_user_info", return_value=creds), \
                mock.patch("googleapiclient.discovery.build") as build:
            self.assertIsNone(self.call())
        build.assert_not_called()
        self.assertEqual(vault.get_gmail_token(), '{"token": "old", "refresh_token": "r"}')

    def test_refresh_success_saves_new_token(self):
        from autopilot import vault
        vault.set_gmail_token('{"token": "old", "refresh_token": "r"}')
        creds = mock.Mock(valid=False, refresh_token="r")
        creds.to_json.return_value = '{"token": "new", "refresh_token": "r"}'
        good = f"https://{HOST}/x/verify/1"
        svc = FakeGmail([[_msg(f'<a href="{good}">v</a>')]])
        with mock.patch("google.oauth2.credentials.Credentials.from_authorized_user_info", return_value=creds), \
                mock.patch("google.auth.transport.requests.Request"), \
                mock.patch("googleapiclient.discovery.build", return_value=svc):
            self.assertEqual(self.call(), good)
        creds.refresh.assert_called_once()
        self.assertEqual(vault.get_gmail_token(), '{"token": "new", "refresh_token": "r"}')


if __name__ == "__main__":
    unittest.main()
