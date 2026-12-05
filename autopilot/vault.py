"""Secrets live only in the macOS Keychain (via keyring). Nothing here writes to disk or logs."""
import re
import secrets
import string

from autopilot.paths import APPLY_EMAIL

WORKDAY = "autopilot-workday-{tenant}"
GMAIL = "autopilot-gmail"
SYMBOLS = "!@#$%^&*-_=+"
LENGTH = 20
_TENANT = re.compile(r"[a-z0-9][a-z0-9-]{1,62}")
# Workday data-center host labels and "www" are not tenants.
_NOT_TENANTS = re.compile(r"(wd([1-9]|1[0-2])|www)")


def validate_tenant(tenant: str) -> str:
    """Lowercased tenant, or ValueError. Data-center labels (wd1-wd12) and www are not tenants."""
    t = (tenant or "").lower()
    if not _TENANT.fullmatch(t) or _NOT_TENANTS.fullmatch(t):
        raise ValueError(f"invalid tenant: {tenant!r}")
    return t


def _service(tenant: str) -> str:
    return WORKDAY.format(tenant=validate_tenant(tenant))


def get_password(tenant: str) -> str | None:
    import keyring   # imported lazily so plain python3 (no venv) can import modules that use vault
    return keyring.get_password(_service(tenant), APPLY_EMAIL)


def new_password(tenant: str) -> str:
    """Generate, store, then return a password. Refuses to overwrite an existing one."""
    import keyring
    service = _service(tenant)
    if keyring.get_password(service, APPLY_EMAIL) is not None:
        raise ValueError(f"password already exists for {tenant.lower()}")
    alphabet = string.ascii_letters + string.digits + SYMBOLS
    while True:
        pw = "".join(secrets.choice(alphabet) for _ in range(LENGTH))
        if all(any(c in group for c in pw) for group in
               (string.ascii_lowercase, string.ascii_uppercase, string.digits, SYMBOLS)):
            break
    keyring.set_password(service, APPLY_EMAIL, pw)
    return pw


def get_gmail_token() -> str | None:
    import keyring
    return keyring.get_password(GMAIL, APPLY_EMAIL)


def set_gmail_token(token_json: str) -> None:
    import keyring
    keyring.set_password(GMAIL, APPLY_EMAIL, token_json)


def get_secret(service: str, account: str) -> str | None:
    """One Keychain item by explicit service/account (the USAJobs key)."""
    import keyring
    return keyring.get_password(service, account)
