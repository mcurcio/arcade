import json
import unittest

from arcade_agent import reconcile
from arcade_agent.system import Clock, Result
from tests.helpers import URI, CabinetTest, FakeClock, FakeRunner, example_profile, packages_index

CFG = "opt/retropie/configs"


def release_repo(version: str) -> dict[str, str]:
    repo = {"arcade": version, "arcade-agent": version, "arcade-defaults": version, "arcade-retroarch": version}
    from arcade_agent import systems
    repo.update({c.package: "1.0+arcade1" for c in systems.CORES})
    return repo


class FakeCabinet(CabinetTest):
    """A cabinet whose apt, dpkg and systemd are fakes that keep their own state."""

    def setUp(self):
        super().setUp()
        self.installed = {"arcade-agent": "0.1.0"}
        self.repos = {"v0.1.0": release_repo("0.1.0"), "v0.2.0": release_repo("0.2.0")}
        self.processes: list[tuple[str, str]] = []
        self.frontend_present = True
        self.fail_install = False
        self.install_asks_reboot = False
        self.runner = FakeRunner()
        r = self.runner
        r.on(["dpkg-query"], lambda argv, cwd: Result(0, "".join(f"{n}\t{v}\tii \n" for n, v in self.installed.items())))
        r.on(["apt-get", "indextargets"], lambda argv, cwd: Result(0, "".join(
            f"{URI.format(tag=t)}\t/lists/{t}_Packages\n" for t in self.repos)))
        r.on(["/usr/lib/apt/apt-helper", "cat-file"], lambda argv, cwd: Result(
            0, packages_index(self.repos[argv[-1].split("/")[-1].split("_")[0]])))
        r.on(["apt-get", "install"], self._install)
        r.on(["apt-get", "remove"], self._remove)
        r.on(["systemctl", "show"], lambda argv, cwd: Result(0, "loaded\n" if self.frontend_present else "not-found\n"))
        self.write("boot/firmware/profile.json", example_profile())
        (self.root / "home/arcade").mkdir(parents=True)

    def _install(self, argv, cwd):
        if self.fail_install:
            return Result(100, "", "E: Unable to fetch some archives")
        for spec in argv:
            if "=" in spec and not spec.startswith(("-", "Dpkg", "DPkg")):
                name, version = spec.split("=", 1)
                self.installed[name] = version
        if "arcade" in self.installed:
            # arcade Depends on the platform, the defaults and the agent at exactly its version.
            for dep in ("arcade-agent", "arcade-defaults", "arcade-retroarch"):
                self.installed[dep] = self.installed["arcade"]
            self.install_defaults()  # what installing arcade-defaults puts on disk
        if self.install_asks_reboot:  # what arcade-controlblock's postinst does when arcade.txt changes
            self.write("run/reboot-required", "")
        return Result(0)

    def _remove(self, argv, cwd):
        for name in argv:
            self.installed.pop(name, None)
        return Result(0)

    def context(self, **kw):
        clock = FakeClock()
        return reconcile.Context(paths=self.paths, runner=self.runner, clock=Clock(clock.now, clock.sleep),
                                 list_processes=lambda: list(self.processes), **kw)

    def run_agent(self, **kw):
        self.runner.calls.clear()
        self.runner.log.clear()
        return reconcile.run(self.context(**kw))

    def systemctl(self):
        return [" ".join(c[1:]) for c in self.runner.commands("systemctl") if c[1] not in ("show", "is-active")]


class FirstBoot(FakeCabinet):
    def test_converges_a_fresh_card(self):
        code, result = self.run_agent()
        self.assertEqual(code, 0, result)
        self.assertEqual(result["result"], "applied")
        self.assertEqual(result["profile"], "fetched")
        self.assertEqual(result["schema"], "bundled")  # nothing installed yet
        self.assertEqual(result["release"], "v0.1.0")
        # apt: the release's source, then the packages at the release's versions.
        self.assertIn("URIs: https://github.com/mcurcio/arcade/releases/download/v0.1.0/",
                      self.read("etc/apt/sources.list.d/arcade.sources"))
        self.assertEqual(self.installed["arcade"], "0.1.0")
        self.assertIn("arcade-lr-fbneo", self.installed)
        self.assertNotIn("arcade-lr-mupen64plus-next", self.installed)  # n64 is not in the profile
        # Rendered settings and units.
        self.assertTrue((self.root / CFG / "snes/Snes9x/Snes9x.rmp").exists())
        self.assertTrue((self.root / "etc/systemd/system/home-arcade-RetroPie-roms.mount").exists())
        self.assertIn("OnCalendar=*-*-* 03:00:00", self.read("etc/systemd/system/arcade-agent.timer.d/window.conf"))
        for folder in ("roms", "BIOS", "saves", "media"):
            self.assertTrue((self.root / "home/arcade/RetroPie" / folder).is_dir())
        units = self.systemctl()
        self.assertIn("daemon-reload", units)
        self.assertIn("enable --now home-arcade-RetroPie-roms.mount", units)
        self.assertIn("restart arcade-agent.timer", units)
        self.assertEqual(result["frontend"], "started")  # stopped for the install, started again
        # The lock was held around the work, and the profile is now the last good one.
        log = self.runner.log
        lock = next(i for i, line in enumerate(log) if line.startswith("spawn systemd-inhibit"))
        self.assertLess(lock, next(i for i, line in enumerate(log) if line.startswith("apt-get")))
        self.assertEqual(self.runner.log[-1], "stop systemd-inhibit")
        self.assertEqual(json.loads(self.read("var/lib/arcade-agent/profile.json"))["release"], "v0.1.0")
        self.assertEqual(json.loads(self.read("var/lib/arcade-agent/last-result.json"))["result"], "applied")

    def test_the_log_line_is_one_json_line(self):
        _, result = self.run_agent()
        line = json.dumps(result, sort_keys=True, separators=(",", ":"))
        self.assertNotIn("\n", line)
        self.assertEqual(json.loads(line)["result"], "applied")


class Steady(FakeCabinet):
    def setUp(self):
        super().setUp()
        self.run_agent()

    def test_second_run_changes_nothing(self):
        code, result = self.run_agent()
        self.assertEqual((code, result["result"]), (0, "unchanged"), result)
        self.assertEqual(result["changed"], [])
        self.assertEqual(result["frontend"], "unchanged")
        self.assertFalse([c for c in self.runner.commands("apt-get") if "install" in c or "remove" in c])
        self.assertEqual(result["schema"], "installed")
        self.assertNotIn("restart arcade-frontend.service", self.systemctl())
        self.assertNotIn("daemon-reload", self.systemctl())

    def test_a_changed_control_restarts_the_frontend(self):
        prof = example_profile()
        prof["controls"]["systems"]["nes"] = {"a": "p1.b3"}
        self.write("boot/firmware/profile.json", prof)
        _, result = self.run_agent()
        self.assertEqual(result["result"], "applied")
        self.assertIn("/opt/retropie/configs/nes/FCEUmm/FCEUmm.rmp", result["changed"])
        self.assertIn("restart arcade-frontend.service", self.systemctl())

    def test_dropped_system_and_game_are_cleaned_up(self):
        prof = example_profile()
        prof["systems"].remove("snes")
        del prof["controls"]["games"]["arcade/galaga"]
        self.write("boot/firmware/profile.json", prof)
        _, result = self.run_agent()
        self.assertNotIn("arcade-lr-snes9x", self.installed)
        self.assertFalse((self.root / CFG / "snes/Snes9x/Snes9x.rmp").exists())
        self.assertFalse((self.root / CFG / "arcade/FinalBurn Neo/galaga.rmp").exists())
        self.assertTrue((self.root / CFG / "arcade/FinalBurn Neo/sf2.rmp").exists())

    def test_files_the_agent_never_wrote_are_left_alone(self):
        mine = self.write(f"{CFG}/snes/Snes9x/mario.rmp", "# the owner's own remap\n")
        prof = example_profile()
        prof["systems"].remove("snes")
        self.write("boot/firmware/profile.json", prof)
        self.run_agent()
        self.assertTrue(mine.exists())

    def test_removed_mount_is_stopped_before_its_unit_goes(self):
        prof = example_profile()
        del prof["mounts"]["media"]
        self.write("boot/firmware/profile.json", prof)
        self.run_agent()
        self.assertIn("disable --now home-arcade-RetroPie-media.mount", self.systemctl())
        self.assertFalse((self.root / "etc/systemd/system/home-arcade-RetroPie-media.mount").exists())
        self.assertIn("stop arcade-frontend.service", self.systemctl())

    def test_new_release_validates_against_that_releases_schema(self):
        prof = example_profile()
        prof["release"] = "v0.2.0"
        self.write("boot/firmware/profile.json", prof)
        fetched = []

        def download(argv, cwd):
            fetched.append(argv[-1])
            from pathlib import Path
            Path(cwd, "arcade-defaults_0.2.0_all.deb").write_bytes(b"")
            return Result(0)

        def extract(argv, cwd):
            from pathlib import Path
            target = Path(argv[-1]) / "usr/share/arcade"
            target.mkdir(parents=True)
            (target / "profile.schema.json").write_text(self.read("usr/share/arcade/profile.schema.json"))
            return Result(0)

        self.runner.on(["apt-get", "download"], download)
        self.runner.on(["dpkg-deb", "-x"], extract)
        _, result = self.run_agent()
        self.assertEqual(result["schema"], "release")
        self.assertEqual(fetched, ["arcade-defaults=0.2.0"])
        self.assertEqual(self.installed["arcade"], "0.2.0")
        self.assertIn("URIs: https://github.com/mcurcio/arcade/releases/download/v0.2.0/",
                      self.read("etc/apt/sources.list.d/arcade.sources"))

    def test_rollback_downgrades_to_exactly_the_named_release(self):
        prof = example_profile()
        prof["release"] = "v0.2.0"
        self.installed.update({n: "0.2.0" for n in ("arcade", "arcade-agent", "arcade-defaults", "arcade-retroarch")})
        prof["release"] = "v0.1.0"
        self.write("boot/firmware/profile.json", prof)
        self.runner.on(["apt-get", "download"], lambda argv, cwd: Result(100, "", "offline"))
        # The installed defaults are 0.2.0's, the profile names 0.1.0: its schema must be fetched, and here
        # it cannot be, so the profile is not trusted and the last good one (also 0.1.0) is applied.
        _, result = self.run_agent()
        self.assertEqual(result["profile"], "last-good")
        install = [c for c in self.runner.commands("apt-get") if "install" in c][-1]
        self.assertIn("--allow-downgrades", install)
        self.assertIn("arcade=0.1.0", install)
        self.assertEqual(self.installed["arcade"], "0.1.0")


class Safety(FakeCabinet):
    def test_invalid_profile_keeps_the_last_good(self):
        self.run_agent()
        bad = example_profile()
        bad["systems"] = ["dreamcast"]
        self.write("boot/firmware/profile.json", bad)
        code, result = self.run_agent()
        self.assertEqual(code, 1)  # converged, but the journal shows a failure to look at
        self.assertEqual(result["profile"], "last-good")
        self.assertTrue(any("dreamcast" in e for e in result["errors"]))
        self.assertEqual(json.loads(self.read("var/lib/arcade-agent/profile.json"))["systems"],
                         example_profile()["systems"])

    def test_unreachable_profile_keeps_the_last_good(self):
        self.run_agent()
        self.write("boot/firmware/arcade.conf", "profile=file:///nowhere.json\n")
        _, result = self.run_agent()
        self.assertEqual(result["profile"], "last-good")
        self.assertIn(result["result"], ("unchanged", "applied"))

    def test_no_profile_at_all_does_nothing(self):
        (self.root / "boot/firmware/profile.json").write_text("not json")
        code, result = self.run_agent()
        self.assertEqual((code, result["result"]), (1, "no-profile"))
        self.assertEqual(self.runner.commands("apt-get"), [])
        self.assertFalse(any(l.startswith("spawn") for l in self.runner.log))

    def test_busy_cabinet_is_left_alone(self):
        self.processes = [("retroarch", "retroarch -L x.so game.zip")]
        code, result = self.run_agent(max_wait=60)
        self.assertEqual((code, result["result"]), (0, "busy"))
        self.assertEqual([c for c in self.runner.commands("apt-get")], [])
        self.assertEqual(self.systemctl(), [])

    def test_game_started_just_before_the_lock(self):
        answers = [[], [("retroarch", "")]]
        ctx = self.context()
        ctx.list_processes = lambda: answers.pop(0) if answers else []
        code, result = reconcile.run(ctx)
        self.assertEqual(result["result"], "busy")
        self.assertEqual(self.runner.commands("apt-get"), [])
        self.assertEqual(self.runner.log[-1], "stop systemd-inhibit")

    def test_failed_install_restarts_the_frontend_and_keeps_the_last_good(self):
        self.run_agent()
        prof = example_profile()
        prof["systems"].append("n64")
        self.write("boot/firmware/profile.json", prof)
        self.fail_install = True
        code, result = self.run_agent()
        self.assertEqual((code, result["result"]), (1, "failed"))
        self.assertTrue(any("Unable to fetch" in e for e in result["errors"]))
        self.assertEqual(result["frontend"], "started")  # never left dark
        self.assertNotIn("n64", json.loads(self.read("var/lib/arcade-agent/profile.json"))["systems"])
        self.assertEqual(self.runner.log[-1], "stop systemd-inhibit")

    def test_frontend_absent_is_not_an_error(self):
        self.frontend_present = False
        code, result = self.run_agent()
        self.assertEqual(code, 0)
        self.assertEqual(result["frontend"], "absent")


class Reboot(FakeCabinet):
    def shutdowns(self):
        return [c for c in self.runner.calls if c[:2] == ["systemctl", "reboot"]]

    def test_no_reboot_when_nothing_asks(self):
        _, result = self.run_agent()
        self.assertNotIn("reboot", result)
        self.assertEqual(self.shutdowns(), [])

    def test_reboots_when_its_install_asked_for_one(self):
        self.install_asks_reboot = True
        code, result = self.run_agent()
        self.assertEqual((code, result["result"], result["reboot"]), (0, "applied", "scheduled"), result)
        self.assertEqual(len(self.shutdowns()), 1)
        self.assertEqual(self.shutdowns()[0], ["systemctl", "reboot", "--when=+1min"])
        # After the lock is released: a blocking shutdown inhibitor would hold up the reboot.
        log = self.runner.log
        self.assertLess(log.index("stop systemd-inhibit"), next(i for i, l in enumerate(log) if l.startswith("systemctl reboot")))

    def test_an_admins_pending_reboot_is_left_to_the_admin(self):
        self.write("run/reboot-required", "")
        _, result = self.run_agent()
        self.assertNotIn("reboot", result)
        self.assertEqual(self.shutdowns(), [])

    def test_failed_converge_reboots_after_the_next_success(self):
        self.install_asks_reboot = True
        self.runner.on(["systemctl", "daemon-reload"], Result(1, "", "Failed to reload"))
        code, result = self.run_agent()
        self.assertEqual((code, result["result"]), (1, "failed"))
        self.assertEqual(self.shutdowns(), [])
        self.runner.rules.pop(0)
        code, result = self.run_agent()  # /run/reboot-required now existed before this run
        self.assertEqual(result.get("reboot"), "scheduled", result)

    def test_busy_cabinet_reboots_later(self):
        self.install_asks_reboot = True
        # Idle for the wait and the check under the lock, then a game starts before the reboot.
        listed = iter([[], [], [("retroarch", "retroarch -L core.so game")]])
        ctx = self.context()
        ctx.list_processes = lambda: next(listed, [("retroarch", "retroarch")])
        self.runner.calls.clear()
        self.runner.log.clear()
        _, result = reconcile.run(ctx)
        self.assertEqual(result["reboot"], "deferred: retroarch is running")
        self.assertEqual(self.shutdowns(), [])


if __name__ == "__main__":
    unittest.main()
