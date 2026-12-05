import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from autopilot import compat
from tests.autopilot.helpers import alive


class Locks(unittest.TestCase):
    def test_second_holder_is_refused_until_the_first_closes(self):
        path = Path(tempfile.mkdtemp()) / ".lock"
        a = os.open(path, os.O_CREAT | os.O_RDWR)
        b = os.open(path, os.O_CREAT | os.O_RDWR)
        try:
            self.assertTrue(compat.try_lock(a))
            self.assertFalse(compat.try_lock(b))
            os.close(a)
            a = None
            self.assertTrue(compat.try_lock(b))
        finally:
            for fd in (a, b):
                if fd is not None:
                    os.close(fd)


class KillTree(unittest.TestCase):
    def test_kills_the_child_and_its_grandchild(self):
        pidfile = Path(tempfile.mkdtemp()) / "gc.pid"
        code = ("import subprocess, sys, time; "
                "gc = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)']); "
                f"open({str(pidfile)!r}, 'w').write(str(gc.pid)); time.sleep(60)")
        proc = subprocess.Popen([sys.executable, "-c", code], **compat.new_group_kwargs())
        deadline = time.monotonic() + 20
        while not (pidfile.exists() and pidfile.read_text()) and time.monotonic() < deadline:
            time.sleep(0.1)
        gc = int(pidfile.read_text())
        compat.kill_tree(proc.pid)
        proc.wait(timeout=10)
        time.sleep(0.5)
        self.assertFalse(alive(gc))
