"""Open a company's new Workday verification link in regular Chrome. python -m autopilot.open_verify TENANT HOST [MINUTES]"""
import subprocess
import sys
from datetime import datetime, timedelta, timezone

from autopilot import gmail


def main(argv) -> int:
    tenant, host = argv[0], argv[1]
    since = datetime.now(timezone.utc) - timedelta(minutes=float(argv[2]) if argv[2:] else 5)
    link = gmail.find_verification_link(sender_domains=["myworkday.com", "otp.workday.com"], since=since,
                                        link_host=host, timeout=90)
    if not link:
        print(f"{tenant}: no verification email")
        return 1
    subprocess.run(["open", "-a", "Google Chrome", link], check=True)
    print(f"{tenant}: opened the verification link")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
