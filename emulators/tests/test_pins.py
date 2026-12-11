"""Tests for pins.py: modules.json, the inputs lock and pinning RetroPie-Setup (standard library only)."""

from __future__ import annotations

import copy
import importlib.util
import json
import shutil
import tempfile
import unittest
from pathlib import Path

EMULATORS = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("pins", EMULATORS / "tools" / "pins.py")
pins = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pins)

# The contract the agent and the release rely on (docs/emulators.md#the-packages).
CORES = ["fbneo", "mame2003-plus", "fceumm", "snes9x", "genesis-plus-gx", "gambatte", "mgba",
         "pcsx-rearmed", "beetle-pce-fast", "stella2014", "mupen64plus-next"]


class ModulesJson(unittest.TestCase):
    def setUp(self) -> None:
        self.data = pins.load()

    def test_the_recorded_inputs_are_current(self) -> None:
        # A recipe or pin change without a version bump would publish different .debs under one
        # version; `pins.py bump` records the new inputs (docs/emulators.md#versions-and-the-inputs-lock).
        self.assertEqual(pins.stale(self.data), [])

    def test_every_package_the_release_needs_is_built(self) -> None:
        packages = {e["package"] for e in self.data["modules"]}
        expected = {"arcade-retropie-common", "arcade-emulationstation", "arcade-retroarch", "arcade-runcommand"}
        expected |= {f"arcade-lr-{core}" for core in CORES}
        self.assertEqual(packages, expected)

    def test_core_packages_are_named_after_their_retropie_module(self) -> None:
        for entry in self.data["modules"]:
            if entry["module"].startswith("lr-"):
                self.assertEqual(entry["package"], f"arcade-{entry['module']}")

    def test_only_n64_is_optional(self) -> None:
        optional = [e["module"] for e in self.data["modules"] if e.get("optional")]
        self.assertEqual(optional, ["lr-mupen64plus-next"])

    def test_every_built_module_pins_its_source_at_a_full_commit(self) -> None:
        for entry in self.data["modules"]:
            if entry.get("kind") == "common" or entry["module"] == "runcommand":
                continue  # RetroPie-Setup's own files: its pin is theirs
            self.assertIn(entry["module"], entry["pins"])

    def test_versions(self) -> None:
        entry = {"version": "1.19.0+git20260505.0832a8d", "revision": 2}
        self.assertEqual(pins.package_version(entry), "1.19.0+git20260505.0832a8d+arcade2")
        self.assertEqual(pins.snapshot_version("0", "20261122", "fb919fb6fa881aaa6279"), "0+git20261122.fb919fb")
        self.assertEqual(pins.release_base("v1.0.0.02"), "1.0.0.02")
        self.assertEqual(pins.release_base("nightly"), "0")

    def test_matrix_and_cache_keys(self) -> None:
        rows = pins.matrix(self.data)
        self.assertEqual(len({r["cache_key"] for r in rows}), len(rows))
        fceumm = next(r for r in rows if r["module"] == "lr-fceumm")
        self.assertIn(self.data["retropie_setup"]["commit"][:12], fceumm["cache_key"])
        self.assertIn(fceumm["version"], fceumm["cache_key"])
        self.assertFalse(fceumm["optional"])

    def test_env_is_shell_quoted(self) -> None:
        text = pins.shell_env(self.data, pins.module(self.data, "lr-fceumm"))
        self.assertIn("PACKAGE=arcade-lr-fceumm\n", text)
        self.assertIn("DEPENDS='arcade-retropie-common, arcade-retroarch, arcade-runcommand'\n", text)


class InputsLock(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        for folder in ("build", "debian", "tools", "common"):
            shutil.copytree(EMULATORS / folder, self.root / folder, ignore=shutil.ignore_patterns("__pycache__"))
        self.data = pins.load()
        self.entry = pins.module(self.data, "lr-fceumm")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_a_recipe_change_changes_the_inputs(self) -> None:
        before = pins.inputs(self.data, self.entry, self.root)
        (self.root / "debian" / "rules").write_text("changed\n")
        self.assertNotEqual(pins.inputs(self.data, self.entry, self.root), before)

    def test_tests_are_not_inputs(self) -> None:
        before = pins.inputs(self.data, self.entry, self.root)
        (self.root / "tools" / "tests").mkdir()
        (self.root / "tools" / "tests" / "x.py").write_text("x\n")
        self.assertEqual(pins.inputs(self.data, self.entry, self.root), before)

    def test_the_materialiser_is_an_input_of_common_only(self) -> None:
        common = pins.module(self.data, "common")
        before = (pins.inputs(self.data, self.entry, self.root), pins.inputs(self.data, common, self.root))
        (self.root / "common" / "arcade_retropie_config.py").write_text("changed\n")
        self.assertEqual(pins.inputs(self.data, self.entry, self.root), before[0])
        self.assertNotEqual(pins.inputs(self.data, common, self.root), before[1])

    def test_a_pin_change_changes_the_inputs_and_the_revision_does_not(self) -> None:
        before = pins.inputs(self.data, self.entry, self.root)
        moved = copy.deepcopy(self.entry)
        moved["pins"]["lr-fceumm"]["commit"] = "0" * 40
        self.assertNotEqual(pins.inputs(self.data, moved, self.root), before)
        bumped = dict(self.entry, revision=self.entry["revision"] + 5)
        self.assertEqual(pins.inputs(self.data, bumped, self.root), before)

    def test_record_bumps_the_revision_or_resets_it_with_a_new_version(self) -> None:
        entry = copy.deepcopy(self.entry)
        entry["inputs"] = "stale"
        revision = entry["revision"]
        pins.record(self.data, entry)
        self.assertEqual(entry["revision"], revision + 1)
        pins.record(self.data, entry, new_version="9+git20270101.abcdef0")
        self.assertEqual((entry["version"], entry["revision"]), ("9+git20270101.abcdef0", 1))


class Apply(unittest.TestCase):
    PIN = {"url": "https://github.com/libretro/libretro-fceumm.git", "branch": "master", "commit": "a" * 40}

    def test_the_commit_is_written_into_rp_module_repo(self) -> None:
        text = 'rp_module_id="lr-fceumm"\nrp_module_repo="git https://github.com/libretro/libretro-fceumm.git master"\n'
        out = pins.pin_repo_line(text, "lr-fceumm", self.PIN)
        self.assertIn(f'rp_module_repo="git https://github.com/libretro/libretro-fceumm.git master {"a" * 40}"', out)

    def test_an_existing_commit_or_function_branch_is_replaced_and_kept(self) -> None:
        text = 'rp_module_repo="git https://github.com/RetroPie/EmulationStation :_get_branch_emulationstation"\n'
        pin = {"url": "https://github.com/RetroPie/EmulationStation", "branch": "stable", "commit": "b" * 40}
        out = pins.pin_repo_line(text, "emulationstation", pin)
        self.assertIn(f':_get_branch_emulationstation {"b" * 40}"', out)
        self.assertEqual(pins.pin_repo_line(out, "emulationstation", pin), out)

    def test_a_moved_repository_is_refused(self) -> None:
        text = 'rp_module_repo="git https://github.com/someone-else/fceumm.git master"\n'
        with self.assertRaises(pins.PinError):
            pins.pin_repo_line(text, "lr-fceumm", self.PIN)

    def test_apply_on_a_checkout(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            script = Path(tmp) / "scriptmodules" / "libretrocores" / "lr-fceumm.sh"
            script.parent.mkdir(parents=True)
            script.write_text('rp_module_repo="git https://github.com/libretro/libretro-fceumm.git master"\n')
            data = {"retropie_setup": {"commit": "c" * 40}, "modules": [{"module": "lr-fceumm", "pins": {"lr-fceumm": self.PIN}}]}
            self.assertEqual(pins.apply(data, Path(tmp)), [f"lr-fceumm {'a' * 40}"])
            self.assertIn("a" * 40, script.read_text())

    def test_validate_refuses_a_short_commit(self) -> None:
        data = json.loads(pins.MODULES_JSON.read_text())
        data["retropie_setup"]["commit"] = "27e63d1"
        with self.assertRaises(pins.PinError):
            pins.validate(data)


if __name__ == "__main__":
    unittest.main()
