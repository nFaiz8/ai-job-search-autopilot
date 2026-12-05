import tempfile
import unittest
from pathlib import Path

from autopilot.adapters.base import Park
from autopilot.ledger import Accounts
from autopilot.make_accounts import pick, run


def row(t, notes="needs account (workday)", status="drafted"):
    return {"status": status, "notes": notes, "source": f"https://{t}.wd1.myworkdayjobs.com/x/job/y/Z_R1"}


class T(unittest.TestCase):
    def test_pick_orders_and_skips(self):
        rows = [row("a"), row("b"), row("b"), row("c"), row("d", "needs account; posting closed"),
                row("e", status="applied")]
        self.assertEqual([(t, n) for t, n, _ in pick(rows, {"c"})], [("b", 2), ("a", 1)])

    def test_two_unconfirmed_in_a_row_stop_the_batch(self):
        acc = Accounts(Path(tempfile.mkdtemp()) / "a.csv")

        def make(url):
            acc.set(url, url, "create-unconfirmed")
            raise Park("stuck")
        self.assertEqual(len(run([(t, 1, t) for t in "abcd"], acc, make)), 2)

    def test_pause_stops(self):
        self.assertEqual(run([("a", 1, "a")], Accounts(Path(tempfile.mkdtemp()) / "a.csv"), None, lambda: True), [])
