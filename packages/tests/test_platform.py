"""Unit tests for the platform packages (docs/platform.md#tests). Standard library only, no root:

    python3 -I -m unittest discover -s packages/tests -v      # from the repository root
"""

from __future__ import annotations

import importlib.machinery
import importlib.util
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import textwrap
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
PACKAGES = REPO / "packages"
DEFAULTS = PACKAGES / "arcade-defaults"
CONTROLBLOCK = PACKAGES / "arcade-controlblock"
SCHEMA = json.loads((REPO / "schema" / "profile.schema.json").read_text(encoding="utf-8"))
DEFS = SCHEMA["$defs"]
SYSTEMS = DEFS["system"]["enum"]
RETROPAD = ("a", "b", "x", "y", "l", "r", "l2", "r2", "l3", "r3", "select", "start", "up", "down", "left", "right")


def load_module(name: str, path: Path):
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_file_location(name, path, loader=loader)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


generate = load_module("arcade_defaults_generate", DEFAULTS / "generate.py")
prepare = load_module("arcade_frontend_prepare", DEFAULTS / "bin" / "arcade-frontend-prepare")
kernel_pin = load_module("arcade_check_kernel_pin", CONTROLBLOCK / "check-kernel-pin.py")


def matches(defname: str, value: str) -> bool:
    return re.search(DEFS[defname]["pattern"], value) is not None


def control_fields(text: str) -> list[dict[str, str]]:
    """debian/control paragraphs with continuation lines joined; comments dropped."""
    paragraphs, current, key = [], {}, None
    for line in text.splitlines():
        if line.startswith("#"):
            continue
        if not line.strip():
            if current:
                paragraphs.append(current)
            current, key = {}, None
        elif line[0] in " \t" and key:
            current[key] += " " + line.strip()
        else:
            key, _, value = line.partition(":")
            current[key] = value.strip()
    if current:
        paragraphs.append(current)
    return paragraphs


class DefaultsTest(unittest.TestCase):
    """defaults.json is what the agent reads (docs/agent.md#the-defaults-the-agent-reads); every
    value in it must be one the profile schema would accept in the same place."""

    def setUp(self) -> None:
        self.defaults = generate.load(DEFAULTS / "defaults.json")

    def test_pins_match_the_arcade_gamepad(self) -> None:
        generate.check(self.defaults)  # raises on a wrong button number, axis or bind

    def test_check_refuses_a_wrong_button_number(self) -> None:
        self.defaults["controlblock"]["pins"]["b1"]["button"] = 3
        with self.assertRaises(generate.DefaultsError):
            generate.check(self.defaults)

    def test_button_numbers_follow_evdev_code_order(self) -> None:
        self.assertEqual(generate.device_button("BTN_A"), 0)
        self.assertEqual(generate.device_button("BTN_SELECT"), 10)
        self.assertEqual(generate.device_button("BTN_START"), 11)
        self.assertEqual(generate.device_axis("ABS_Y-"), "-1")
        self.assertEqual(generate.device_axis("ABS_X+"), "+0")

    def test_wiring_is_schema_valid_and_complete_for_board_one(self) -> None:
        wiring = self.defaults["wiring"]
        for input_name, position in wiring.items():
            self.assertTrue(matches("controlblockInput", input_name), input_name)
            self.assertTrue(matches("panelPosition", position), position)
        expected = {f"cb1.p{p}.{c}" for p in (1, 2) for c in generate.CONTROLS}
        self.assertEqual(set(wiring), expected)
        self.assertEqual(len(set(wiring.values())), len(wiring), "two inputs on one position")

    def test_hotkeys_are_schema_valid_and_on_player_one(self) -> None:
        allowed = DEFS["hotkeys"]["properties"]
        for name, position in self.defaults["hotkeys"].items():
            self.assertIn(name, allowed)
            self.assertTrue(matches("panelPosition", position))
            self.assertIsNotNone(generate.hotkey_pin(self.defaults, position), name)
        self.assertIn("enable", self.defaults["hotkeys"])

    def test_a_layout_for_every_system_and_every_layout_valid(self) -> None:
        self.assertEqual(sorted(self.defaults["layouts"]), sorted(SYSTEMS))
        files = {p.stem: p for p in (DEFAULTS / "layouts").glob("*.json")}
        for name in self.defaults["layouts"].values():
            self.assertIn(name, files)
        for name, path in files.items():
            with self.subTest(layout=name):
                self.assertTrue(matches("name", name))
                layout = json.loads(path.read_text(encoding="utf-8"))
                self.assertEqual(set(layout), {"description", "buttons"})
                self.assertIsInstance(layout["description"], str)
                for button, position in layout["buttons"].items():
                    self.assertIn(button, RETROPAD)
                    self.assertTrue(matches("playerPosition", position), position)
                # A layout replaces the system's map, so coin and start must stay mapped.
                self.assertEqual(layout["buttons"]["select"], "p1.coin")
                self.assertEqual(layout["buttons"]["start"], "p1.start")
                positions = list(layout["buttons"].values())
                self.assertEqual(len(set(positions)), len(positions), "two buttons on one position")

    def test_the_example_profiles_layouts_and_shaders_exist(self) -> None:
        example = json.loads((REPO / "examples" / "profile.example.json").read_text(encoding="utf-8"))
        for game in example.get("controls", {}).get("games", {}).values():
            if "layout" in game:
                self.assertTrue((DEFAULTS / "layouts" / f"{game['layout']}.json").is_file(), game["layout"])
        for shader in example.get("video", {}).get("shader", {}).values():
            if shader != "none":
                self.assertTrue((DEFAULTS / "shaders" / f"{shader}.glslp").is_file(), shader)
        self.assertEqual(example["frontend"]["theme"], self.defaults["theme"])

    def test_a_shader_for_every_system_and_its_sources_shipped(self) -> None:
        shaders = self.defaults["shaders"]
        self.assertEqual(sorted(shaders), sorted(SYSTEMS))
        for system in ("gb", "gba"):
            self.assertEqual(shaders[system], "lcd3x")
        for system in set(SYSTEMS) - {"gb", "gba"}:
            self.assertEqual(shaders[system], "crt-pi")
        for name in set(shaders.values()):
            preset = DEFAULTS / "shaders" / f"{name}.glslp"
            self.assertTrue(matches("name", name))
            text = preset.read_text(encoding="utf-8")
            shader0 = re.search(r'^shader0\s*=\s*"?([^"\n]+)"?', text, re.M)
            self.assertIsNotNone(shader0, preset)
            self.assertTrue((preset.parent / shader0.group(1)).is_file(), shader0.group(1))

    def test_theme_and_window(self) -> None:
        self.assertTrue(matches("name", self.defaults["theme"]))
        window = SCHEMA["properties"]["updates"]["properties"]["window"]["pattern"]
        self.assertRegex(self.defaults["updates"]["window"], window)


class GenerateTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.dest = Path(self.tmp.name)
        self.files = generate.build(REPO / "schema" / "profile.schema.json", self.dest)
        self.share = self.dest / "usr" / "share" / "arcade"
        self.defaults = generate.load(DEFAULTS / "defaults.json")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_tree(self) -> None:
        names = {str(p.relative_to(self.share)) for p in self.files}
        for name in ("defaults.json", "profile.schema.json", "retroarch/retroarch.cfg",
                     "retroarch/autoconfig/ControlBlock Arcade Gamepad.cfg",
                     "emulationstation/es_input.cfg", "emulationstation/es_settings.cfg",
                     "shaders/crt-pi.glslp", "shaders/lcd3x.glslp", "shaders/glsl/crt-pi.glsl",
                     "shaders/glsl/lcd3x.glsl", "layouts/snes.json", "layouts/six-button.json"):
            self.assertIn(name, names)
        self.assertTrue(all(p.is_file() for p in self.files))

    def test_schema_is_the_repositorys(self) -> None:
        self.assertEqual((self.share / "profile.schema.json").read_bytes(),
                         (REPO / "schema" / "profile.schema.json").read_bytes())

    def test_autoconfig_binds_every_pin(self) -> None:
        text = (self.share / "retroarch" / "autoconfig" / "ControlBlock Arcade Gamepad.cfg").read_text()
        self.assertIn('input_device = "ControlBlock Arcade Gamepad"\n', text)
        self.assertIn('input_driver = "udev"\n', text)
        for pin in self.defaults["controlblock"]["pins"].values():
            if "button" in pin:
                self.assertIn(f'input_{pin["retropad"]}_btn = "{pin["button"]}"\n', text)
            else:
                self.assertIn(f'input_{pin["retropad"]}_axis = "{pin["axis"]}"\n', text)

    def test_retroarch_config_hotkeys(self) -> None:
        text = (self.share / "retroarch" / "retroarch.cfg").read_text()
        self.assertIn('input_enable_hotkey_btn = "10"\n', text)  # coin
        self.assertIn('input_exit_emulator_btn = "11"\n', text)  # start
        self.assertIn('input_state_slot_increase_axis = "+0"\n', text)  # right
        self.assertIn('savefile_directory = "/home/arcade/RetroPie/saves"\n', text)
        self.assertIn('config_save_on_exit = "false"\n', text)
        for line in text.splitlines():
            if line and not line.startswith("#"):
                self.assertRegex(line, r'^[a-z0-9_]+ = "[^"]*"$')

    def test_es_input(self) -> None:
        root = ET.parse(self.share / "emulationstation" / "es_input.cfg").getroot()
        self.assertEqual(root.tag, "inputList")
        pad, keyboard = root.findall("inputConfig")
        self.assertEqual(pad.get("deviceName"), "ControlBlock Arcade Gamepad")
        self.assertEqual(keyboard.get("type"), "keyboard")
        inputs = {i.get("name"): i for i in pad.findall("input")}
        for name in ("up", "down", "left", "right", "a", "b", "start", "select", "hotkeyenable"):
            self.assertIn(name, inputs)
        self.assertEqual((inputs["a"].get("type"), inputs["a"].get("id")), ("button", "0"))  # b1 accepts
        self.assertEqual((inputs["up"].get("type"), inputs["up"].get("id"), inputs["up"].get("value")),
                         ("axis", "1", "-1"))
        self.assertEqual(inputs["hotkeyenable"].get("id"), inputs["select"].get("id"))

    def test_es_settings_theme(self) -> None:
        text = (self.share / "emulationstation" / "es_settings.cfg").read_text()
        self.assertIn('<string name="ThemeSet" value="carbon-2021" />', text)
        self.assertNotIn("@", text)


class PrepareTest(unittest.TestCase):
    """arcade-frontend-prepare seeds only what is missing (docs/platform.md#the-frontend)."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        generate.build(REPO / "schema" / "profile.schema.json", root / "pkg")
        self.share = root / "pkg" / "usr" / "share" / "arcade"
        self.home = root / "home" / "arcade"
        self.home.mkdir(parents=True)
        self.retropie_es = root / "opt" / "retropie" / "configs" / "all" / "emulationstation"

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def run_prepare(self) -> list[str]:
        return prepare.prepare(self.home, self.share, self.retropie_es)

    def test_fresh_home_without_retropie(self) -> None:
        done = self.run_prepare()
        es = self.home / ".emulationstation"
        self.assertFalse(es.is_symlink())
        self.assertEqual((es / "es_input.cfg").read_text(),
                         (self.share / "emulationstation" / "es_input.cfg").read_text())
        self.assertTrue((es / "es_settings.cfg").is_file())
        self.assertTrue((self.home / ".config/retroarch/autoconfig/ControlBlock Arcade Gamepad.cfg").is_file())
        self.assertEqual(len(done), 3)
        self.assertEqual(self.run_prepare(), [], "a second run changes nothing")

    def test_links_to_retropies_folder(self) -> None:
        self.retropie_es.parent.mkdir(parents=True)
        self.run_prepare()
        link = self.home / ".emulationstation"
        self.assertTrue(link.is_symlink())
        self.assertTrue((self.retropie_es / "es_settings.cfg").is_file())

    def test_existing_settings_are_left_alone(self) -> None:
        es = self.home / ".emulationstation"
        es.mkdir()
        (es / "es_settings.cfg").write_text("mine")
        self.run_prepare()
        self.assertEqual((es / "es_settings.cfg").read_text(), "mine")

    def test_merges_the_gamepad_into_an_existing_input_config(self) -> None:
        es = self.home / ".emulationstation"
        es.mkdir()
        (es / "es_input.cfg").write_text(textwrap.dedent("""\
            <?xml version="1.0"?>
            <inputList>
            \t<inputConfig type="joystick" deviceName="Some USB Pad" deviceGUID="abc">
            \t\t<input name="a" type="button" id="5" value="1" />
            \t</inputConfig>
            </inputList>
            """))
        self.run_prepare()
        root = ET.parse(es / "es_input.cfg").getroot()
        names = [c.get("deviceName") for c in root.findall("inputConfig")]
        self.assertEqual(names, ["Some USB Pad", "ControlBlock Arcade Gamepad"])
        before = (es / "es_input.cfg").read_text()
        self.run_prepare()
        self.assertEqual((es / "es_input.cfg").read_text(), before)

    def test_unreadable_input_config_is_left_alone(self) -> None:
        es = self.home / ".emulationstation"
        es.mkdir()
        (es / "es_input.cfg").write_text("<inputList>")
        done = self.run_prepare()
        self.assertEqual((es / "es_input.cfg").read_text(), "<inputList>")
        self.assertTrue(any("left" in d for d in done))

    def test_autoconfig_is_kept_equal_to_the_release(self) -> None:
        target = self.home / ".config/retroarch/autoconfig/ControlBlock Arcade Gamepad.cfg"
        target.parent.mkdir(parents=True)
        target.write_text("stale")
        self.run_prepare()
        self.assertEqual(target.read_text(),
                         (self.share / "retroarch/autoconfig/ControlBlock Arcade Gamepad.cfg").read_text())


class PowerOffTest(unittest.TestCase):
    """power-off waits for blocking shutdown inhibitors (docs/platform.md#the-power-switch)."""

    LIST = "WHO UID USER PID COMM WHAT WHY MODE"

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.bin = Path(self.tmp.name)
        self.log = self.bin / "log"
        self.lists = self.bin / "lists"

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def fake(self, name: str, body: str) -> None:
        path = self.bin / name
        path.write_text("#!/bin/sh\n" + body)
        path.chmod(path.stat().st_mode | stat.S_IXUSR)

    def run_power_off(self, lists: list[str], max_wait: int = 100) -> list[str]:
        # Each systemd-inhibit --list call prints the next scripted answer (the last one repeats).
        for i, text in enumerate(lists):
            (self.bin / f"list{i}").write_text(text)
        self.fake("systemd-inhibit", f"""n=$(cat "{self.lists}" 2>/dev/null || echo 0)
f="{self.bin}/list$n"; [ -f "$f" ] || f="{self.bin}/list{len(lists) - 1}"
cat "$f"; echo $((n + 1)) > "{self.lists}"; echo inhibit-list >> "{self.log}"
""")
        self.fake("systemctl", f'echo "systemctl $*" >> "{self.log}"\n')
        self.fake("sleep", f'echo "sleep $*" >> "{self.log}"\n')
        env = dict(os.environ, PATH=f"{self.bin}:/usr/bin:/bin", ARCADE_POWER_OFF_POLL="5",
                   ARCADE_POWER_OFF_MAX_WAIT=str(max_wait))
        subprocess.run(["sh", str(CONTROLBLOCK / "power-off.sh")], env=env, check=True, capture_output=True)
        return self.log.read_text().splitlines()

    def test_powers_off_at_once_without_blockers(self) -> None:
        delay = "NetworkManager 0 root 400 NetworkManager sleep NetworkManager needs to turn off networks delay\n"
        self.assertEqual(self.run_power_off([delay]), ["inhibit-list", "systemctl poweroff"])

    def test_waits_for_the_agents_lock(self) -> None:
        held = "arcade-agent 0 root 812 systemd-inhibit shutdown:sleep arcade-agent is converging block\n"
        log = self.run_power_off([held, held, ""])
        self.assertEqual(log, ["inhibit-list", "sleep 5", "inhibit-list", "sleep 5", "inhibit-list",
                               "systemctl poweroff"])

    def test_gives_up_after_the_maximum_wait(self) -> None:
        held = "x 0 root 1 x shutdown y block\n"
        log = self.run_power_off([held], max_wait=10)
        self.assertEqual(log[-1], "systemctl poweroff")
        self.assertEqual(log.count("sleep 5"), 2)

    def test_poweroff_is_not_checked_by_systemctl(self) -> None:
        # systemctl --check-inhibitors=yes would refuse while the frontend user is logged in.
        text = (CONTROLBLOCK / "power-off.sh").read_text()
        self.assertIn("exec systemctl poweroff\n", text)
        self.assertNotIn("--check-inhibitors=yes\n", text.split("set -u", 1)[1])


class KernelPinTest(unittest.TestCase):
    INDEX = textwrap.dedent("""\
        Package: linux-image-rpi-2712
        Version: 1:6.18.60-1+rpt1
        Depends: x

        Package: linux-image-rpi-2712
        Version: 1:6.18.65-1+rpt1

        Package: linux-base-rpi-2712
        Version: 1:6.18.65-1+rpt1

        Package: linux-headers-rpi-2712
        Version: 1:6.18.65-1+rpt1
        """)

    def test_the_shipped_pin(self) -> None:
        names, version = kernel_pin.read_pin((CONTROLBLOCK / "kernel.pref").read_text())
        self.assertIn("linux-image-rpi-2712", names)
        self.assertRegex(version, r"^1:6\.\d+\.\d+-\d+\+rpt\d+$")
        text = (CONTROLBLOCK / "kernel.pref").read_text()
        self.assertIn("Pin-Priority: 999\n", text)  # up to the pin, never a downgrade past it

    def test_versions_compare_as_dpkg_does(self) -> None:
        cmp = kernel_pin.compare_versions
        for low, high in [("1:6.18.60-1+rpt1", "1:6.18.65-1+rpt1"), ("6.12.9", "6.12.10"),
                          ("1.0~rc1", "1.0"), ("0.1.0~pr12.34", "0.1.0"), ("1.0", "1:0.1"),
                          ("1.0-1", "1.0-1+rpt1"), ("1.0a", "1.0+")]:
            with self.subTest(low=low, high=high):
                self.assertLess(cmp(low, high), 0)
                self.assertGreater(cmp(high, low), 0)
        self.assertEqual(cmp("1:6.18.65-1+rpt1", "1:6.18.65-1+rpt1"), 0)

    def test_check(self) -> None:
        pin = "Package: linux-image-rpi-2712 linux-base-rpi-2712\nPin: version 1:6.18.60-1+rpt1\nPin-Priority: 999\n"
        errors, warnings = kernel_pin.check(pin, self.INDEX)
        self.assertEqual(len(errors), 1)  # linux-base-rpi-2712 has no 6.18.60
        self.assertIn("newest is 1:6.18.65-1+rpt1", warnings[0])
        pin = pin.replace("6.18.60", "6.18.65")
        self.assertEqual(kernel_pin.check(pin, self.INDEX), ([], []))
        errors, _ = kernel_pin.check(pin.replace("6.18.65", "6.18.99"), self.INDEX)
        self.assertEqual(len(errors), 2)


class CitationsTest(unittest.TestCase):
    def test_every_cited_platform_anchor_exists(self) -> None:
        links = load_module("arcade_check_links", REPO / "scripts" / "check-links.py")
        anchors = links.anchors(REPO / "docs" / "platform.md")
        sources = [p for p in PACKAGES.rglob("*") if p.is_file() and "__pycache__" not in p.parts]
        sources.append(REPO / ".github" / "workflows" / "platform.yml")
        cited = set()
        for path in sources:
            for anchor in re.findall(r"docs/platform\.md#([a-z0-9-]+)", path.read_text(encoding="utf-8")):
                cited.add(anchor)
                self.assertIn(anchor, anchors, f"{path.relative_to(REPO)} cites docs/platform.md#{anchor}")
        self.assertGreater(len(cited), 5)


class PackagingTest(unittest.TestCase):
    def test_metapackage_depends_on_the_release_at_its_own_version(self) -> None:
        source, binary = control_fields((PACKAGES / "arcade" / "debian" / "control").read_text())
        self.assertEqual(binary["Architecture"], "all")
        depends = [d.strip() for d in binary["Depends"].split(",")]
        expected = ["arcade-agent", "arcade-controlblock", "arcade-defaults"]
        self.assertEqual(depends[:3], [f"{p} (= ${{binary:Version}})" for p in expected])
        # The emulator packages carry their own versions, filled in from emulators/modules.json.
        self.assertEqual(depends[3:], ["${arcade:Emulators}", "${misc:Depends}"])
        self.assertNotIn("Recommends", binary)
        self.assertNotIn("Suggests", binary)

    def test_metapackage_names_the_emulator_packages_at_their_recorded_versions(self) -> None:
        depends = load_module("arcade_emulator_depends", PACKAGES / "emulator-depends.py")
        modules = json.loads((REPO / "emulators" / "modules.json").read_text(encoding="utf-8"))["modules"]
        recorded = {m["package"]: f"{m['version']}+arcade{m['revision']}" for m in modules}
        self.assertEqual(
            depends.depends(),
            ", ".join(f"{p} (= {recorded[p]})"
                      for p in ("arcade-emulationstation", "arcade-retroarch", "arcade-runcommand")))

    def test_architectures(self) -> None:
        for package, arch in (("arcade-defaults", "all"), ("arcade-controlblock", "arm64")):
            paragraphs = control_fields((PACKAGES / package / "debian" / "control").read_text())
            self.assertEqual(paragraphs[1]["Architecture"], arch)
            self.assertEqual(paragraphs[1]["Package"], package)

    def test_controlblock_pin_is_a_full_commit_and_recorded(self) -> None:
        commit = re.search(r"^COMMIT=([0-9a-f]+)$", (CONTROLBLOCK / "fetch-upstream.sh").read_text(), re.M)
        self.assertIsNotNone(commit)
        self.assertEqual(len(commit.group(1)), 40)
        self.assertIn(commit.group(1), (CONTROLBLOCK / "debian" / "copyright").read_text())

    def test_arcade_txt(self) -> None:
        lines = [l for l in (CONTROLBLOCK / "arcade.txt").read_text().splitlines() if l and not l.startswith("#")]
        self.assertIn("dtparam=spi=on", lines)
        for line in lines:
            self.assertRegex(line, r"^[a-z_]+=\S+$")

    def test_driver_unit(self) -> None:
        unit = (CONTROLBLOCK / "systemd" / "arcade-controlblock.service").read_text()
        self.assertIn("ExecStart=/usr/bin/controlblock\n", unit)
        self.assertIn("DefaultDependencies=no\n", unit)
        self.assertNotIn("Conflicts=shutdown.target", unit)
        rules = (CONTROLBLOCK / "debian" / "rules").read_text()
        self.assertIn("--no-start --no-stop-on-upgrade --no-restart-after-upgrade", rules)

    def test_switch_off_hook_hands_over_to_power_off(self) -> None:
        self.assertIn("exec /usr/lib/arcade-controlblock/power-off\n",
                      (CONTROLBLOCK / "controlblockswitchoff.sh").read_text())

    def test_frontend_unit(self) -> None:
        unit = (DEFAULTS / "systemd" / "arcade-frontend.service").read_text()
        for line in ("User=arcade", "TTYPath=/dev/tty1", "PAMName=login", "Environment=SDL_VIDEODRIVER=kmsdrm",
                     "ExecStart=/usr/bin/emulationstation", "WantedBy=multi-user.target",
                     "ExecStartPre=-/usr/lib/arcade-defaults/arcade-frontend-prepare"):
            self.assertIn(line + "\n", unit)
        rules = (DEFAULTS / "debian" / "rules").read_text()
        self.assertIn("--no-start --no-stop-on-upgrade --no-restart-after-upgrade", rules)


if __name__ == "__main__":
    unittest.main()
