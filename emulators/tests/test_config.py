"""Tests for arcade-retropie-config: seeds, shared ini keys and es_systems.cfg (standard library only)."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import tempfile
import unittest
from pathlib import Path

EMULATORS = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("arcade_retropie_config",
                                              EMULATORS / "common" / "arcade_retropie_config.py")
config = importlib.util.module_from_spec(spec)
spec.loader.exec_module(config)

CFG = "/opt/retropie/configs"
NES_RA = f"{CFG}/nes/retroarch.cfg"
NES_EMU = f"{CFG}/nes/emulators.cfg"


def sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


class Cabinet(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.logs: list[str] = []

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def p(self, absolute: str) -> Path:
        return self.root / absolute.lstrip("/")

    def install(self, package: str, *, seeds=(), ini=(), systems=(), files=None) -> None:
        folder = self.root / config.FRAGMENTS / package
        manifest = {"format": 1, "package": package, "module": package.removeprefix("arcade-"),
                    "seeds": list(seeds), "ini": list(ini), "systems": list(systems)}
        for path, text in (files or {}).items():
            target = folder / "seeds" / path.lstrip("/")
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text)
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "manifest.json").write_text(json.dumps(manifest))

    def remove(self, package: str) -> None:
        folder = self.root / config.FRAGMENTS / package
        for path in sorted(folder.rglob("*"), reverse=True):
            path.rmdir() if path.is_dir() else path.unlink()
        folder.rmdir()

    def apply(self) -> list[str]:
        return config.Config(self.root, log=self.logs.append).apply()

    def fceumm(self, text: str = "# nes\n") -> None:
        self.install(
            "arcade-lr-fceumm",
            seeds=[{"path": f"{CFG}/nes", "type": "dir", "mode": "0755", "owner": "root"},
                   {"path": NES_RA, "type": "file", "mode": "0644", "owner": "root", "sha256": sha(text)}],
            ini=[{"path": NES_EMU, "key": "lr-fceumm", "value": "retroarch -L fceumm.so", "mode": "own"},
                 {"path": NES_EMU, "key": "default", "value": "lr-fceumm", "mode": "default-emulator"}],
            systems=[{"name": "nes", "fullname": "Nintendo Entertainment System", "path": "/home/arcade/RetroPie/roms/nes",
                      "extension": ".nes .zip", "command": "runcommand nes %ROM%", "platform": "nes", "theme": "nes"}],
            files={NES_RA: text},
        )

    def fbneo(self) -> None:
        self.install(
            "arcade-lr-fbneo",
            ini=[{"path": NES_EMU, "key": "lr-fbneo-nes", "value": "retroarch -L fbneo.so --subsystem nes", "mode": "own"},
                 {"path": f"{CFG}/all/retroarch-core-options.cfg", "key": "fbneo-diagnostic-input",
                  "value": "Hold Start", "mode": "default"}],
            systems=[{"name": "arcade", "fullname": "Arcade", "path": "/home/arcade/RetroPie/roms/arcade",
                      "extension": ".zip", "command": "runcommand arcade %ROM%", "platform": "arcade", "theme": "arcade"}],
        )


class Seeds(Cabinet):
    def test_missing_seeds_are_created(self) -> None:
        self.fceumm()
        changed = self.apply()
        self.assertEqual(self.p(NES_RA).read_text(), "# nes\n")
        self.assertIn(NES_RA, changed)

    def test_a_changed_file_is_never_overwritten_on_upgrade(self) -> None:
        self.fceumm("# v1\n")
        self.apply()
        self.p(NES_RA).write_text("# the owner's\n")
        self.fceumm("# v2\n")
        self.apply()
        self.assertEqual(self.p(NES_RA).read_text(), "# the owner's\n")

    def test_an_untouched_file_follows_its_package_upgrade(self) -> None:
        self.fceumm("# v1\n")
        self.apply()
        self.fceumm("# v2\n")
        self.apply()
        self.assertEqual(self.p(NES_RA).read_text(), "# v2\n")

    def test_a_file_that_was_there_before_is_kept(self) -> None:
        self.p(NES_RA).parent.mkdir(parents=True)
        self.p(NES_RA).write_text("# before arcade\n")
        self.fceumm()
        self.apply()
        self.assertEqual(self.p(NES_RA).read_text(), "# before arcade\n")

    def test_removal_takes_untouched_seeds_and_leaves_changed_ones(self) -> None:
        self.fceumm()
        self.apply()
        self.remove("arcade-lr-fceumm")
        self.apply()
        self.assertFalse(self.p(NES_RA).exists())
        self.assertFalse(self.p(f"{CFG}/nes").exists())

        self.fceumm()
        self.apply()
        self.p(NES_RA).write_text("# changed\n")
        self.remove("arcade-lr-fceumm")
        self.apply()
        self.assertEqual(self.p(NES_RA).read_text(), "# changed\n")
        self.assertTrue(self.p(f"{CFG}/nes").is_dir())

    def test_retroarch_main_config_includes_the_arcade_base_settings_first(self) -> None:
        main = f"{CFG}/all/retroarch.cfg"
        include = '#include "/usr/share/arcade/retroarch/retroarch.cfg"'

        def retroarch(text: str) -> None:
            self.install("arcade-retroarch", seeds=[
                {"path": main, "type": "file", "mode": "0644", "owner": "arcade", "sha256": sha(text)},
            ], files={main: text})

        retroarch('savefile_directory = "default"\n')
        self.assertIn(main, self.apply())
        lines = self.p(main).read_text().splitlines()
        # RetroArch keeps the first value per key, so the include comes before the seed's own keys.
        self.assertLess(lines.index(include), lines.index('savefile_directory = "default"'))
        self.assertNotIn(main, self.apply())  # idempotent
        retroarch("# v2\n")
        self.apply()
        self.assertEqual(self.p(main).read_text().splitlines()[-2:], [include, "# v2"])  # untouched: upgraded
        self.remove("arcade-retroarch")
        self.apply()
        self.assertFalse(self.p(main).exists())  # untouched: removed with its package

    def test_symlink_seeds(self) -> None:
        link = "/home/arcade/.emulationstation"
        self.install("arcade-emulationstation", seeds=[
            {"path": link, "type": "symlink", "target": f"{CFG}/all/emulationstation", "owner": "root", "mode": "0777"}])
        self.apply()
        self.assertEqual(os.readlink(self.p(link)), f"{CFG}/all/emulationstation")
        self.remove("arcade-emulationstation")
        self.apply()
        self.assertFalse(self.p(link).is_symlink())

    def test_apply_is_idempotent(self) -> None:
        self.fceumm()
        self.fbneo()
        self.apply()
        self.assertEqual(self.apply(), [])

    def test_unknown_fragment_format_is_refused(self) -> None:
        folder = self.root / config.FRAGMENTS / "arcade-x"
        folder.mkdir(parents=True)
        (folder / "manifest.json").write_text(json.dumps({"format": 99}))
        with self.assertRaises(config.ConfigError):
            self.apply()


class SharedIni(Cabinet):
    def values(self, absolute: str) -> dict[str, str]:
        return {m.group(1): m.group(2) for m in map(config.INI_LINE.match, self.p(absolute).read_text().splitlines()) if m}

    def test_emulators_merge_across_packages(self) -> None:
        self.fceumm()
        self.fbneo()
        self.apply()
        self.assertEqual(self.values(NES_EMU), {
            "lr-fbneo-nes": "retroarch -L fbneo.so --subsystem nes",
            "lr-fceumm": "retroarch -L fceumm.so",
            "default": "lr-fceumm",
        })

    def test_a_chosen_default_is_kept(self) -> None:
        self.fceumm()
        self.fbneo()
        self.apply()
        text = self.p(NES_EMU).read_text().replace('default = "lr-fceumm"', 'default = "lr-fbneo-nes"')
        self.p(NES_EMU).write_text(text)
        self.apply()
        self.assertEqual(self.values(NES_EMU)["default"], "lr-fbneo-nes")

    def test_removing_a_core_drops_its_lines_and_a_default_naming_it(self) -> None:
        self.fceumm()
        self.fbneo()
        self.apply()
        self.remove("arcade-lr-fceumm")
        self.apply()
        self.assertEqual(self.values(NES_EMU), {"lr-fbneo-nes": "retroarch -L fbneo.so --subsystem nes"})

    def test_the_last_emulator_takes_the_file_with_it(self) -> None:
        self.fceumm()
        self.apply()
        self.remove("arcade-lr-fceumm")
        self.apply()
        self.assertFalse(self.p(NES_EMU).exists())

    def test_defaults_never_override_a_value(self) -> None:
        options = f"{CFG}/all/retroarch-core-options.cfg"
        self.p(options).parent.mkdir(parents=True)
        self.p(options).write_text('# options\nfbneo-diagnostic-input = "None"\n')
        self.fbneo()
        self.apply()
        self.assertEqual(self.p(options).read_text(), '# options\nfbneo-diagnostic-input = "None"\n')

    def test_comments_and_foreign_keys_survive(self) -> None:
        self.p(NES_EMU).parent.mkdir(parents=True)
        self.p(NES_EMU).write_text('# mine\nmy-emu = "x"\n')
        self.fceumm()
        self.apply()
        self.remove("arcade-lr-fceumm")
        self.apply()
        self.assertEqual(self.p(NES_EMU).read_text(), '# mine\nmy-emu = "x"\n')


class Systems(Cabinet):
    def test_systems_follow_the_installed_packages(self) -> None:
        self.fceumm()
        self.fbneo()
        self.apply()
        text = self.p("/" + config.ES_SYSTEMS).read_text()
        self.assertLess(text.index("<name>arcade</name>"), text.index("<name>nes</name>"))
        self.assertIn("<path>/home/arcade/RetroPie/roms/nes</path>", text)
        self.remove("arcade-lr-fceumm")
        self.apply()
        self.assertNotIn("<name>nes</name>", self.p("/" + config.ES_SYSTEMS).read_text())

    def test_render_escapes_xml(self) -> None:
        text = config.render_systems({"x": {"name": "x", "fullname": "A & B"}})
        self.assertIn("A &amp; B", text)


if __name__ == "__main__":
    unittest.main()
