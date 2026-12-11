"""Tests for capture.py: sorting what a module's install and configure did (standard library only)."""

from __future__ import annotations

import importlib.util
import json
import os
import tempfile
import unittest
from pathlib import Path

EMULATORS = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("capture", EMULATORS / "tools" / "capture.py")
capture = importlib.util.module_from_spec(spec)
spec.loader.exec_module(capture)

ES_BEFORE = """<systemList>
  <system><name>arcade</name><fullname>Arcade</fullname><path>/home/arcade/RetroPie/roms/arcade</path>
    <extension>.zip</extension><command>rc arcade</command><platform>arcade</platform><theme>arcade</theme></system>
</systemList>
"""
ES_AFTER = ES_BEFORE.replace("</systemList>", """  <system><name>nes</name><fullname>Nintendo</fullname><path>/home/arcade/RetroPie/roms/nes</path>
    <extension>.nes</extension><command>rc nes</command><platform>nes</platform><theme>nes</theme></system>
</systemList>""")


class Classify(unittest.TestCase):
    def test_paths(self) -> None:
        owned = ["/opt/retropie/configs/all/retroarch/shaders"]
        cases = {
            "/opt/retropie/libretrocores/lr-fceumm/fceumm_libretro.so": "files",
            "/opt/retropie/supplementary/kmsxx/kmsprint-rp": "files",
            "/opt/retropie/lib/inifuncs.sh": "files",
            "/usr/bin/emulationstation": "files",
            "/etc/emulationstation/themes/carbon-2021/theme.xml": "files",
            "/etc/udev/rules.d/99-input.rules": "files",
            "/opt/retropie/configs/all/retroarch/shaders/crt.glslp": "files",
            "/opt/retropie/configs": "seed",
            "/opt/retropie": "files",
            "/opt/retropie/configs/nes/retroarch.cfg": "seed",
            "/opt/retropie/configs/all/retroarch.cfg": "seed",
            "/home/arcade/RetroPie/roms/nes": "seed",
            "/home/arcade/.emulationstation": "seed",
            "/opt/retropie/configs/nes/emulators.cfg": "ini",
            "/opt/retropie/configs/all/retroarch-core-options.cfg": "ini",
            "/opt/retropie/configs/all/autoconf.cfg": "ini",
            "/etc/emulationstation/es_systems.cfg": "systems",
            "/etc/emulationstation/es_systems.cfg.bak": "ignore",
        }
        for path, kind in cases.items():
            self.assertEqual(capture.classify(path, owned), kind, path)

    def test_the_global_emulators_cfg_is_a_seed_not_merged(self) -> None:
        # configs/all/emulators.cfg holds runcommand's per-ROM choices, which arcade-agent renders.
        self.assertEqual(capture.classify("/opt/retropie/configs/all/emulators.cfg", []), "ini")


class Diffs(unittest.TestCase):
    def test_ini_modes(self) -> None:
        entries = capture.ini_entries("/opt/retropie/configs/nes/emulators.cfg", 'lr-x = "a"\n',
                                      'lr-x = "a"\nlr-fceumm = "ra -L f.so"\ndefault = "lr-fceumm"\n')
        self.assertEqual([(e["key"], e["mode"]) for e in entries], [("lr-fceumm", "own"), ("default", "default-emulator")])
        options = capture.ini_entries("/opt/retropie/configs/all/retroarch-core-options.cfg", None, 'k = "v"\n')
        self.assertEqual(options, [{"path": "/opt/retropie/configs/all/retroarch-core-options.cfg",
                                    "key": "k", "value": "v", "mode": "default"}])

    def test_systems_added(self) -> None:
        entries = capture.system_entries(ES_BEFORE, ES_AFTER)
        self.assertEqual([e["name"] for e in entries], ["nes"])
        self.assertEqual(entries[0]["path"], "/home/arcade/RetroPie/roms/nes")


class EndToEnd(unittest.TestCase):
    """A fake root: snapshot, run a pretend install and configure, capture."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "fs"
        self.stage = Path(self.tmp.name) / "stage"
        self.roots = ["/opt/retropie", "/etc/emulationstation", "/home/arcade"]
        self.write("/opt/retropie/configs/all/autoconf.cfg", "# autoconf\n")
        self.write("/etc/emulationstation/es_systems.cfg", ES_BEFORE)
        (self.root / "home/arcade/RetroPie/roms").mkdir(parents=True)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def write(self, absolute: str, text: str, mode: int = 0o644) -> None:
        path = self.root / absolute.lstrip("/")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        os.chmod(path, mode)

    def test_capture(self) -> None:
        before = capture.snapshot(self.roots, self.root)
        before_text = {"/etc/emulationstation/es_systems.cfg": ES_BEFORE,
                       "/opt/retropie/configs/all/autoconf.cfg": "# autoconf\n"}
        self.write("/opt/retropie/libretrocores/lr-fceumm/fceumm_libretro.so", "ELF", 0o755)
        self.write("/opt/retropie/libretrocores/lr-fceumm/.git/HEAD", "ref")
        self.write("/opt/retropie/configs/nes/retroarch.cfg", "# nes\n")
        self.write("/opt/retropie/configs/nes/emulators.cfg", 'lr-fceumm = "ra"\ndefault = "lr-fceumm"\n')
        self.write("/opt/retropie/configs/all/autoconf.cfg", '# autoconf\nes_swap_a_b = "0"\n')
        self.write("/etc/emulationstation/es_systems.cfg", ES_AFTER)
        self.write("/etc/emulationstation/es_systems.cfg.bak", ES_BEFORE)
        (self.root / "home/arcade/RetroPie/roms/nes").mkdir()
        os.symlink("/opt/retropie/configs/all/emulationstation", self.root / "home/arcade/.emulationstation")
        after = capture.snapshot(self.roots, self.root)

        manifest = capture.capture(before, after, self.stage, package="arcade-lr-fceumm", module="lr-fceumm",
                                   owned=[], live=self.root, before_text=before_text)

        packaged = self.stage / "root/opt/retropie/libretrocores/lr-fceumm/fceumm_libretro.so"
        self.assertEqual(packaged.read_text(), "ELF")
        self.assertEqual(oct(packaged.stat().st_mode & 0o777), "0o755")
        self.assertFalse((self.stage / "root/opt/retropie/libretrocores/lr-fceumm/.git").exists())
        self.assertIn("/opt/retropie/libretrocores/lr-fceumm", (self.stage / "sources.txt").read_text())

        seeds = {s["path"]: s for s in manifest["seeds"]}
        self.assertEqual(set(seeds), {"/opt/retropie/configs/nes", "/opt/retropie/configs/nes/retroarch.cfg",
                                      "/home/arcade/RetroPie/roms/nes", "/home/arcade/.emulationstation"})
        self.assertEqual(seeds["/home/arcade/.emulationstation"]["target"], "/opt/retropie/configs/all/emulationstation")
        self.assertEqual((self.stage / "fragment/seeds/opt/retropie/configs/nes/retroarch.cfg").read_text(), "# nes\n")

        self.assertEqual({(e["path"].rsplit("/", 1)[1], e["key"], e["mode"]) for e in manifest["ini"]}, {
            ("emulators.cfg", "lr-fceumm", "own"), ("emulators.cfg", "default", "default-emulator"),
            ("autoconf.cfg", "es_swap_a_b", "default")})
        self.assertEqual([s["name"] for s in manifest["systems"]], ["nes"])
        self.assertEqual(json.loads((self.stage / "fragment/manifest.json").read_text()), manifest)
        self.assertFalse((self.stage / "root/etc/emulationstation/es_systems.cfg.bak").exists())


if __name__ == "__main__":
    unittest.main()
