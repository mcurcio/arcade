import unittest

from arcade_agent import mounts, timer
from tests.helpers import CabinetTest, example_profile


class Mounts(CabinetTest):
    def test_escape_matches_systemd_escape_path(self):
        self.assertEqual(mounts.escape_path("/home/arcade/RetroPie/roms"), "home-arcade-RetroPie-roms")
        self.assertEqual(mounts.escape_path("/srv/my-roms/a b"), "srv-my\\x2droms-a\\x20b")
        self.assertEqual(mounts.escape_path("/.hidden"), "\\x2ehidden")
        self.assertEqual(mounts.escape_path("/"), "-")

    def test_units_from_the_profile(self):
        units = mounts.desired_units(example_profile(), self.paths)
        names = sorted(p.name for p in units)
        self.assertEqual(names, ["home-arcade-RetroPie-BIOS.mount", "home-arcade-RetroPie-media.mount",
                                 "home-arcade-RetroPie-roms.mount", "home-arcade-RetroPie-saves.mount"])
        roms = units[self.paths.unit_dir / "home-arcade-RetroPie-roms.mount"]
        self.assertIn("What=nas.example:/srv/roms\n", roms)
        self.assertIn("Where=/home/arcade/RetroPie/roms\n", roms)
        self.assertIn("Type=nfs\n", roms)
        self.assertIn("Options=ro,vers=4.2\n", roms)
        self.assertIn("WantedBy=remote-fs.target\n", roms)
        saves = units[self.paths.unit_dir / "home-arcade-RetroPie-saves.mount"]
        self.assertIn("Options=rw\n", saves)  # no options given: the agent's default for saves

    def test_only_named_mounts(self):
        units = mounts.desired_units({"mounts": {"roms": {"source": "nas.example:/srv/roms"}}}, self.paths)
        self.assertEqual([p.name for p in units], ["home-arcade-RetroPie-roms.mount"])


class Timer(unittest.TestCase):
    def test_window(self):
        self.assertEqual(timer.window_seconds("03:00-05:00"), ("03:00", 7200))
        self.assertEqual(timer.window_seconds("23:30-01:00"), ("23:30", 5400))  # wraps past midnight
        self.assertEqual(timer.window_seconds("04:00-04:00"), ("04:00", 86400))

    def test_bad_window(self):
        with self.assertRaises(ValueError):
            timer.window_seconds("3:00-5:00")

    def test_dropin(self):
        text = timer.dropin_text("23:30-01:00")
        self.assertIn("OnCalendar=\nOnCalendar=*-*-* 23:30:00\n", text)
        self.assertIn("RandomizedDelaySec=5340\n", text)


if __name__ == "__main__":
    unittest.main()
