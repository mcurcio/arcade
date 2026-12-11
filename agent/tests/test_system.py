import unittest

from arcade_agent import system
from tests.helpers import CabinetTest, FakeClock, FakeRunner


class Idle(unittest.TestCase):
    def test_busy_when_a_game_runs(self):
        self.assertIsNone(system.busy_reason([("emulationstatio", "/opt/retropie/supplementary/emulationstation/emulationstation")]))
        self.assertIsNotNone(system.busy_reason([("retroarch", "retroarch -L core.so rom.zip")]))
        self.assertIsNotNone(system.busy_reason([("bash", "bash /opt/retropie/supplementary/runcommand/runcommand.sh 0 _SYS_ nes x")]))

    def test_waits_then_proceeds(self):
        clock = FakeClock()
        answers = [[("retroarch", "")], [("retroarch", "")], []]
        reason = system.wait_until_idle(lambda: answers.pop(0), system.Clock(clock.now, clock.sleep), 600, 30)
        self.assertIsNone(reason)
        self.assertEqual(clock.sleeps, [30, 30])

    def test_gives_up_after_max_wait(self):
        clock = FakeClock()
        reason = system.wait_until_idle(lambda: [("retroarch", "")], system.Clock(clock.now, clock.sleep), 100, 30)
        self.assertIn("retroarch", reason)
        self.assertGreaterEqual(clock.t, 100)

    def test_reads_proc(self):
        # The real /proc of the test machine: this process is in it, and is not a game.
        found = system.running_processes()
        self.assertTrue(found)


class Proc(CabinetTest):
    def test_fake_proc_tree(self):
        self.write("proc/12/comm", "retroarch\n")
        self.write("proc/12/cmdline", "retroarch\0-L\0x.so\0")
        self.write("proc/self/comm", "x")
        found = system.running_processes(self.root / "proc")
        self.assertEqual(found, [("retroarch", "retroarch -L x.so")])


class Inhibit(unittest.TestCase):
    def test_lock_is_held_for_the_block_only(self):
        runner = FakeRunner()
        with system.InhibitorLock(runner):
            runner.log.append("work")
        self.assertTrue(runner.log[0].startswith("spawn systemd-inhibit --what=shutdown:sleep"))
        self.assertIn("--mode=block", runner.log[0])
        self.assertEqual(runner.log[1:], ["work", "stop systemd-inhibit"])

    def test_released_on_error(self):
        runner = FakeRunner()
        with self.assertRaises(RuntimeError), system.InhibitorLock(runner):
            raise RuntimeError("boom")
        self.assertEqual(runner.log[-1], "stop systemd-inhibit")


if __name__ == "__main__":
    unittest.main()
