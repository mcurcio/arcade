"""The units and the Debian package description stay consistent with the code."""

import configparser
import re
import unittest
from pathlib import Path

AGENT = Path(__file__).resolve().parents[1]


def unit(name: str) -> configparser.ConfigParser:
    parser = configparser.ConfigParser(strict=False, interpolation=None)
    parser.optionxform = str
    parser.read(AGENT / "systemd" / name)
    return parser


class Units(unittest.TestCase):
    def test_service_is_a_oneshot_run(self):
        svc = unit("arcade-agent.service")
        self.assertEqual(svc["Service"]["Type"], "oneshot")
        self.assertEqual(svc["Service"]["ExecStart"], "/usr/bin/arcade-agent run")
        self.assertIn("network-online.target", svc["Unit"]["Wants"])
        self.assertNotIn("Install", svc)  # started by the timer only

    def test_failed_converge_is_retried(self):
        svc = unit("arcade-agent.service")
        self.assertEqual(svc["Service"]["Restart"], "on-failure")
        self.assertIn("RestartSec", svc["Service"])
        # Bounded, so a profile that can never converge does not retry forever.
        self.assertIn("StartLimitIntervalSec", svc["Unit"])
        self.assertIn("StartLimitBurst", svc["Unit"])

    def test_boot_timer_runs_soon_after_every_boot(self):
        tmr = unit("arcade-agent-boot.timer")
        self.assertEqual(tmr["Timer"]["OnBootSec"], "30s")
        self.assertEqual(tmr["Timer"]["Unit"], "arcade-agent.service")
        self.assertEqual(tmr["Install"]["WantedBy"], "timers.target")
        # systemd adds a timer's random delay to every trigger in it, OnBootSec included.
        self.assertNotIn("RandomizedDelaySec", tmr["Timer"])
        self.assertNotIn("OnCalendar", tmr["Timer"])

    def test_nightly_timer_has_no_boot_trigger(self):
        tmr = unit("arcade-agent.timer")
        self.assertIn("OnCalendar", tmr["Timer"])
        self.assertIn("RandomizedDelaySec", tmr["Timer"])
        for key in ("OnBootSec", "OnStartupSec", "OnActiveSec"):
            self.assertNotIn(key, tmr["Timer"])
        self.assertEqual(tmr["Install"]["WantedBy"], "timers.target")

    def test_window_dropin_targets_the_nightly_timer(self):
        from arcade_agent.paths import Paths
        from arcade_agent.reconcile import TIMER_UNIT
        self.assertEqual(TIMER_UNIT, "arcade-agent.timer")
        self.assertEqual(Paths().timer_dropin.parent.name, TIMER_UNIT + ".d")

    def test_dpkg_repair_runs_before_the_agent(self):
        rep = unit("arcade-dpkg-repair.service")
        self.assertIn("dpkg --configure -a", rep["Service"]["ExecStart"])
        self.assertIn("arcade-agent.service", rep["Unit"]["Before"])

    def test_setup_message_stops_once_converged(self):
        msg = unit("arcade-setup-message.service")
        self.assertEqual(msg["Unit"]["ConditionPathExists"], "!/var/lib/arcade-agent/profile.json")
        # The script opens tty1 for every redraw: a getty starting there hangs up an earlier descriptor.
        self.assertTrue(msg["Service"]["ExecStart"].endswith(" /dev/tty1"))
        self.assertNotIn("TTYPath", msg["Service"])
        # Starting the frontend stops the message: tty1 is EmulationStation's then.
        self.assertEqual(msg["Unit"]["Conflicts"], "arcade-frontend.service")
        from arcade_agent.paths import Paths
        self.assertEqual(str(Paths().last_good), "/var/lib/arcade-agent/profile.json")


class Package(unittest.TestCase):
    def test_install_file_names_existing_files(self):
        for line in (AGENT / "debian" / "arcade-agent.install").read_text().splitlines():
            source = line.split()[0]
            with self.subTest(source):
                self.assertTrue(list(AGENT.glob(source)), source)

    def test_every_module_is_installed(self):
        install = (AGENT / "debian" / "arcade-agent.install").read_text()
        self.assertIn("arcade_agent/*.py", install)
        self.assertIn("arcade_agent/data/profile.schema.json", install)

    def test_depends(self):
        control = (AGENT / "debian" / "control").read_text()
        self.assertIn("Architecture: all", control)
        depends = re.search(r"^Depends:(.*?)(?=^\S)", control, re.S | re.M).group(1)
        for package in ("python3", "systemd", "nfs-common", "apt"):
            self.assertRegex(depends, rf"\b{re.escape(package)}\b")

    def test_units_are_never_restarted_by_maintainer_scripts(self):
        rules = (AGENT / "debian" / "rules").read_text()
        self.assertIn("--no-start", rules)
        self.assertIn("--no-restart-after-upgrade", rules)
        self.assertIn("--no-stop-on-upgrade", rules)
        self.assertIn("unittest", (AGENT / "build-deb.sh").read_text())  # tests run before every build

    def test_standard_library_only(self):
        import sys
        allowed = set(sys.stdlib_module_names) | {"arcade_agent"}
        for path in (AGENT / "arcade_agent").glob("*.py"):
            for match in re.finditer(r"^\s*(?:from|import)\s+([a-zA-Z_][\w]*)", path.read_text(), re.M):
                with self.subTest(path.name, module=match.group(1)):
                    self.assertIn(match.group(1), allowed)


if __name__ == "__main__":
    unittest.main()
