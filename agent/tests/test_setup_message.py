"""The first-boot message's script (docs/agent.md#the-first-boot-message), run with stand-ins for
systemctl and who: when it draws on the terminal and when it stops."""

import os
import stat
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "systemd" / "setup-message.sh"


class SetupMessage(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.bin = self.dir / "bin"
        self.bin.mkdir()
        self.tty = self.dir / "tty1"
        self.tty.write_text("")
        self.done = self.dir / "profile.json"
        self.stub("systemctl", "exit 3")  # the frontend is not active
        self.stub("who", "exit 0")  # nobody logged in

    def stub(self, name, body):
        path = self.bin / name
        path.write_text(f"#!/bin/sh\n{body}\n")
        path.chmod(path.stat().st_mode | stat.S_IEXEC)

    def start(self):
        env = {**os.environ, "PATH": f"{self.bin}:{os.environ['PATH']}"}
        proc = subprocess.Popen(["sh", str(SCRIPT), str(self.done), str(self.tty)], env=env)
        self.addCleanup(lambda: proc.poll() is None and proc.kill())
        return proc

    def wait_for_text(self):
        deadline = time.monotonic() + 10
        while "Setting up this cabinet" not in self.tty.read_text():
            self.assertLess(time.monotonic(), deadline, "the message was never drawn")
            time.sleep(0.05)

    def test_draws_until_the_cabinet_is_converged(self):
        proc = self.start()
        self.wait_for_text()
        self.assertIsNone(proc.poll())
        self.done.write_text("{}")
        self.assertEqual(proc.wait(timeout=10), 0)

    def test_stops_without_drawing_once_the_frontend_runs(self):
        self.stub("systemctl", '[ "$*" = "is-active --quiet arcade-frontend.service" ]')
        self.assertEqual(self.start().wait(timeout=10), 0)
        self.assertEqual(self.tty.read_text(), "")

    def test_stops_once_someone_logs_in_on_its_terminal(self):
        proc = self.start()
        self.wait_for_text()
        self.tty.write_text("")
        self.stub("who", "echo 'admin    tty1         2026-12-12 10:00'")
        self.assertEqual(proc.wait(timeout=10), 0)
        self.assertEqual(self.tty.read_text(), "")

    def test_a_login_on_another_terminal_does_not_stop_it(self):
        self.stub("who", "echo 'admin    pts/0        2026-12-12 10:00 (192.0.2.1)'")
        proc = self.start()
        self.wait_for_text()
        self.assertIsNone(proc.poll())

    def test_a_terminal_it_cannot_open_is_skipped(self):
        self.tty = self.dir / "missing" / "tty1"
        proc = self.start()
        time.sleep(0.5)
        self.assertIsNone(proc.poll())
        self.done.write_text("{}")
        self.assertEqual(proc.wait(timeout=10), 0)


if __name__ == "__main__":
    unittest.main()
