import json
import os
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from autopilot import ask_user
from autopilot.ask_user import APPLE_EPOCH


def blob(text: str) -> bytes:
    raw = text.encode()
    n = bytes([len(raw)]) if len(raw) < 0x80 else b"\x81" + len(raw).to_bytes(2, "little")
    return b"\x04\x0bstreamtyped\x81\xe8\x03\x84\x01@\x84\x84\x84\x12NSAttributedString\x00\x84\x84\x08NSObject\x00" \
           b"\x85\x92\x84\x84\x84\x08NSString\x01\x94\x84\x01+" + n + raw + b"\x86\x84\x02iI\x01"


class Env(unittest.TestCase):
    def setUp(self):
        self.base = Path(tempfile.mkdtemp())
        self.db = self.base / "chat.db"
        con = sqlite3.connect(self.db)
        con.execute("CREATE TABLE message (ROWID INTEGER PRIMARY KEY, text TEXT, attributedBody BLOB, "
                    "date INTEGER, is_from_me INTEGER)")
        con.commit()
        con.close()
        self.sent = []
        p = mock.patch.dict(os.environ, {"AUTOPILOT_ASK": "1", "AUTOPILOT_ASK_MODE": "text"})
        p.start()
        self.addCleanup(p.stop)

    def msg(self, text=None, body=None, mine=0, future=0):
        ns = int((time.time() - APPLE_EPOCH + future) * 1e9)
        con = sqlite3.connect(self.db)
        con.execute("INSERT INTO message (text, attributedBody, date, is_from_me) VALUES (?,?,?,?)",
                    (text, body, ns, mine))
        con.commit()
        con.close()

    def send(self, m):
        self.sent.append(m)
        return True

    def ask(self, q="Are you over 18?", options=None, timeout=0.3, **kw):
        return ask_user.ask(q, options, "Acme", "EE Intern", timeout, base=self.base, db=self.db, send=self.send,
                            poll_s=0.01, **kw)


class Helpers(Env):
    def test_normalize(self):
        self.assertEqual(ask_user.normalize("  Are YOU   over 18?!  "), "are you over 18")

    def test_attributed_body_decode(self):
        self.assertEqual(ask_user.decode_attributed(blob("Q7 yes")), "Q7 yes")
        long = "Q7 " + "x" * 200
        self.assertEqual(ask_user.decode_attributed(blob(long)), long)
        self.assertEqual(ask_user.decode_attributed(blob("café")), "café")
        self.assertIsNone(ask_user.decode_attributed(None))
        self.assertIsNone(ask_user.decode_attributed(b"junk"))

    def test_pick_option(self):
        o = ["Yes", "No", "Not sure"]
        self.assertEqual(ask_user.pick_option("no", o), "No")
        self.assertEqual(ask_user.pick_option("Not", o), "Not sure")
        self.assertEqual(ask_user.pick_option("sure", o), "Not sure")
        self.assertIsNone(ask_user.pick_option("n", o))        # ambiguous prefix, index 13 out of range
        self.assertEqual(ask_user.pick_option("B", ["Red", "Green"]), "Green")
        self.assertIsNone(ask_user.pick_option("purple", o))

    def test_message_fits(self):
        m = ask_user.build_message("Q7", "Acme", "EE Intern", "q" * 2000, ["A", "B"])
        self.assertLessEqual(len(m), 600)
        self.assertTrue(m.endswith('Reply "Q7 <answer>"'))
        self.assertIn("Options: A / B", m)

    def test_lookup(self):
        ask_user.save_answer("Are you over 18?", "Yes", ["Yes", "No"], "Acme", self.base)
        self.assertEqual(ask_user.lookup("are you OVER 18", None, self.base), "Yes")
        self.assertEqual(ask_user.lookup("Are you over 18", ["No", "yes"], self.base), "yes")
        self.assertIsNone(ask_user.lookup("Are you over 18", ["Maybe"], self.base))
        self.assertIsNone(ask_user.lookup("other", None, self.base))


class Asking(Env):
    def test_saved_answer_never_texts(self):
        ask_user.save_answer("Why us?", "Cool", None, "Acme", self.base)
        self.assertEqual(self.ask("Why us?"), "Cool")
        self.assertEqual(self.sent, [])

    def test_reply_by_code_case_insensitive_even_from_me(self):
        self.msg(text="q1: Because robots", mine=1)
        self.assertEqual(self.ask("Why us?"), "Because robots")
        self.assertTrue(self.sent[0].startswith('Q1 Acme - EE Intern: "Why us?"'))
        st = json.loads((self.base / "ask-state.json").read_text())
        self.assertEqual(st["pending"], {})
        self.assertEqual(ask_user.lookup("Why us?", None, self.base), "Because robots")

    def test_outgoing_question_is_ignored(self):
        outgoing = ask_user.build_message("Q1", "Acme", "EE Intern", "Why us?", None)
        self.msg(text=outgoing, mine=1)
        self.assertIsNone(self.ask("Why us?"))

    def test_reply_in_attributed_body_and_option_mapping(self):
        self.msg(body=blob("Q1 not"), mine=1)
        self.assertEqual(self.ask("Sure?", ["Yes", "No", "Not sure"]), "Not sure")

    def test_other_code_ignored(self):
        self.msg(text="Q10 yes")
        self.assertIsNone(self.ask())

    def test_unmatched_option_nudges_once_then_accepts_later_reply(self):
        self.msg(text="Q1 purple")
        calls = []

        def sleeper(s):
            calls.append(s)
            if len(calls) == 2:
                self.msg(text="Q1 B")
            time.sleep(0.01)
        a = ask_user.ask("Colour?", ["Red", "Green"], "Acme", "EE", 5, base=self.base, db=self.db, send=self.send,
                         poll_s=0.01, sleep=sleeper)
        self.assertEqual(a, "Green")
        nudges = [m for m in self.sent if "didn't match" in m]
        self.assertEqual(len(nudges), 1)

    def test_old_messages_ignored(self):
        self.msg(text="Q1 yes", future=-3600)
        self.assertIsNone(self.ask())

    def test_timeout_leaves_pending(self):
        self.assertIsNone(self.ask("Why us?", ["A", "B"]))
        st = json.loads((self.base / "ask-state.json").read_text())
        self.assertEqual(st["pending"]["Q1"]["options"], ["A", "B"])
        self.assertEqual(ask_user.pending_code("why us", self.base), "Q1")

    def test_disabled_by_env(self):
        with mock.patch.dict(os.environ, {"AUTOPILOT_ASK": "0"}):
            ask_user.save_answer("Why us?", "Cool", None, "Acme", self.base)
            self.assertIsNone(self.ask("Why us?"))
        self.assertEqual(self.sent, [])

    def test_pause_and_dry_run_do_not_text(self):
        (self.base / "PAUSE").write_text("")
        self.assertIsNone(self.ask())
        (self.base / "PAUSE").unlink()
        self.assertIsNone(self.ask(dry_run=True))
        ask_user.save_answer("Why us?", "Cool", None, "Acme", self.base)
        self.assertEqual(self.ask("Why us?", dry_run=True), "Cool")
        self.assertEqual(self.sent, [])

    def test_late_reply_collected(self):
        self.assertIsNone(self.ask("Colour?", ["Red", "Green"], timeout=0.05))
        self.msg(text="Q1 red")
        self.assertEqual(ask_user.collect_late_replies(base=self.base, db=self.db), 1)
        self.assertEqual(ask_user.lookup("Colour?", ["Red", "Green"], self.base), "Red")
        self.assertEqual(json.loads((self.base / "ask-state.json").read_text())["pending"], {})
        self.assertEqual(ask_user.collect_late_replies(base=self.base, db=self.db), 0)

    def test_late_reply_not_matching_options_stays_pending(self):
        self.assertIsNone(self.ask("Colour?", ["Red", "Green"], timeout=0.05))
        self.msg(text="Q1 purple")
        self.assertEqual(ask_user.collect_late_replies(base=self.base, db=self.db), 0)
        self.assertIn("Q1", json.loads((self.base / "ask-state.json").read_text())["pending"])

    def test_send_failure_returns_none(self):
        self.assertIsNone(ask_user.ask("Q?", None, "A", "R", 1, base=self.base, db=self.db, send=lambda m: False))

    def test_cli_exit_codes(self):
        with mock.patch.object(ask_user, "ask", return_value=None):
            self.assertEqual(ask_user.main(["ask", "--company", "A", "--role", "R", "--question", "Q"]), 2)
        with mock.patch.object(ask_user, "ask", return_value="Yes") as m:
            self.assertEqual(ask_user.main(["ask", "--company", "A", "--role", "R", "--question", "Q",
                                            "--option", "Yes", "--option", "No"]), 0)
            self.assertEqual(m.call_args[0][1], ["Yes", "No"])


if __name__ == "__main__":
    unittest.main()


class QueueMode(Env):
    def test_queue_mode_records_pending_without_texting(self):
        with mock.patch.dict(os.environ, {"AUTOPILOT_ASK_MODE": "queue"}):
            got = ask_user.ask("Portfolio link?", None, "Acme", "EE Intern", base=self.base, db=self.db,
                               send=self.sent.append)
            again = ask_user.ask("Portfolio link?", None, "Acme", "EE Intern", base=self.base, db=self.db,
                                 send=self.sent.append)
        self.assertIsNone(got)
        self.assertIsNone(again)
        self.assertEqual(self.sent, [])
        pending = json.loads((self.base / "ask-state.json").read_text())["pending"]
        self.assertEqual(len(pending), 1)          # the same question is queued once

    def test_queue_mode_uses_saved_answer(self):
        ask_user.save_answer("GPA band?", "Below 3.0", ["Below 3.0", "3.0+"], "Acme", self.base)
        with mock.patch.dict(os.environ, {"AUTOPILOT_ASK_MODE": "queue"}):
            got = ask_user.ask("GPA band?", ["Below 3.0", "3.0+"], "Acme", "EE", base=self.base, db=self.db,
                               send=self.sent.append)
        self.assertEqual(got, "Below 3.0")


class QueueModePostsToPage(Env):
    def test_new_question_is_pushed_to_the_page_once(self):
        with mock.patch.dict(os.environ, {"AUTOPILOT_ASK_MODE": "queue"}), \
                mock.patch("autopilot.review_page.push_now") as push_now:
            for _ in range(2):
                ask_user.ask("Portfolio link?", None, "Acme", "EE Intern", base=self.base, db=self.db,
                             send=self.sent.append)
        push_now.assert_called_once_with(self.base)
        self.assertEqual(self.sent, [])
