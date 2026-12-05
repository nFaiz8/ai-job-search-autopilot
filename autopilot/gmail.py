"""Read-only Gmail access, used for one thing: finding an account-verification link.

The link is only ever returned, never fetched.
"""
import base64
import html
import json
import re
import sys
import time
from datetime import datetime
from email.utils import parseaddr
from pathlib import Path

from autopilot.ats import _host

SCOPES = ["https://www.googleapis.com/auth/gmail.readonly"]
LINK = re.compile(r"https://[^\s\"'<>]+")
VERIFY_WORDS = re.compile(r"verif|activat|confirm", re.I)


def authorize(client_secret: Path) -> None:
    from google_auth_oauthlib.flow import InstalledAppFlow

    from autopilot import vault
    creds = InstalledAppFlow.from_client_secrets_file(str(client_secret), SCOPES).run_local_server(port=0)
    vault.set_gmail_token(creds.to_json())
    print("Gmail read-only token stored in Keychain.")


def _service():
    """Build the Gmail client, or return None if there is no usable token (never raises)."""
    try:
        from google.auth.transport.requests import Request
        from google.oauth2.credentials import Credentials
        from googleapiclient.discovery import build

        from autopilot import vault
        raw = vault.get_gmail_token()
        if not raw:
            return None
        creds = Credentials.from_authorized_user_info(json.loads(raw), SCOPES)
        if not creds.valid:
            if not creds.refresh_token:
                return None
            creds.refresh(Request())
            vault.set_gmail_token(creds.to_json())
        return build("gmail", "v1", credentials=creds, cache_discovery=False)
    except Exception:
        return None


def _texts(payload: dict):
    body = payload.get("body", {}).get("data")
    if body:
        yield base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)).decode("utf-8", "replace")
    for part in payload.get("parts", []) or []:
        yield from _texts(part)


DOMAIN = re.compile(r"(?i)[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+")


def _sender_ok(msg: dict, sender_domains: list) -> bool:
    for h in msg.get("payload", {}).get("headers", []) or []:
        if h.get("name", "").lower() == "from":
            addr = parseaddr(h.get("value", ""))[1].lower()
            domain = addr.rpartition("@")[2]
            return any(domain == d.lower() or domain.endswith("." + d.lower()) for d in sender_domains)
    return False


def _link_ok(url: str, link_host: str) -> bool:
    host = _host(url)   # https only, no userinfo
    link_host = link_host.lower()
    return host is not None and (host == link_host or host.endswith("." + link_host))


def _poll(svc, query: str, since_ms: int, sender_domains: list, link_host: str) -> str | None:
    listing = svc.users().messages().list(userId="me", q=query).execute()
    for ref in listing.get("messages", []) or []:
        try:   # one undecodable message must not hide a later valid one
            url = _link_in(svc.users().messages().get(userId="me", id=ref["id"], format="full").execute(),
                           since_ms, sender_domains, link_host)
        except Exception:  # noqa: BLE001
            continue
        if url:
            return url
    return None


def _link_in(msg: dict, since_ms: int, sender_domains: list, link_host: str) -> str | None:
    if int(msg.get("internalDate", 0) or 0) < since_ms or not _sender_ok(msg, sender_domains):
        return None
    for text in _texts(msg.get("payload", {})):
        for url in LINK.findall(text):
            url = html.unescape(url.rstrip(").,;"))
            if _link_ok(url, link_host) and VERIFY_WORDS.search(url):
                return url
    return None


def find_verification_link(sender_domains: list, since: datetime, link_host: str, service=None, timeout=300,
                           interval=15, sleep=time.sleep, clock=time.monotonic) -> str | None:
    if not sender_domains or not all(isinstance(d, str) and DOMAIN.fullmatch(d) for d in sender_domains):
        return None    # domains go into the Gmail search string; only plain hostnames are allowed
    svc = service or _service()
    if svc is None:
        return None
    since_ms = int(since.timestamp() * 1000)
    query = "(" + " OR ".join(f"from:{d}" for d in sender_domains) + f") after:{int(since.timestamp())}"
    deadline = clock() + timeout
    while True:
        try:
            found = _poll(svc, query, since_ms, sender_domains, link_host)
        except Exception:  # noqa: BLE001 - a Gmail/API hiccup is an empty poll; the caller parks on None
            found = None
        if found:
            return found
        if clock() + interval > deadline:
            return None
        sleep(interval)


if __name__ == "__main__":
    if sys.argv[1:2] == ["authorize"]:
        authorize(Path(sys.argv[2]))
