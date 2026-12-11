import unittest

from arcade_agent import render
from arcade_agent.render import Defaults
from tests.helpers import CabinetTest, example_profile

CFG = "opt/retropie/configs"


def lines(text: str) -> dict[str, str]:
    return {k.strip(): v.strip().strip('"') for k, v in
            (line.split("=", 1) for line in text.splitlines() if "=" in line and not line.startswith("#"))}


class Remaps(CabinetTest):
    def setUp(self):
        super().setUp()
        self.install_defaults()

    def rendered(self, prof=None, keys=()):
        return render.render(prof or example_profile(), Defaults.load(self.paths), self.paths, list(keys))

    def remap(self, out, rel):
        return lines(out.files[self.root / CFG / rel])

    def test_system_remap_per_core_follows_the_profile(self):
        out = self.rendered()
        # snes: y=b1 b=b2 x=b4 a=b5 laid over the "pad" layout.
        snes = self.remap(out, "snes/Snes9x/Snes9x.rmp")
        ids = render.RETROPAD_IDS
        # b1 is wired to the gamepad's "b" bind (DEFAULTS pins), and now drives RetroPad y.
        self.assertEqual(snes["input_player1_btn_b"], str(ids["y"]))
        self.assertEqual(snes["input_player1_btn_a"], str(ids["b"]))   # b2
        self.assertEqual(snes["input_player1_btn_x"], str(ids["x"]))   # b4
        self.assertEqual(snes["input_player1_btn_l"], str(ids["a"]))   # b5
        self.assertEqual(snes["input_player1_btn_y"], str(render.UNMAPPED))  # b3: its layout key moved away
        self.assertEqual(snes["input_player1_btn_up"], str(ids["up"]))  # the stick, implicitly
        # Player 2 gets the same map on its own gamepad.
        self.assertEqual(snes["input_player2_btn_b"], str(ids["y"]))
        # A system with no profile override renders the layout as is: b1 -> b, identity.
        nes = self.remap(out, "nes/FCEUmm/FCEUmm.rmp")
        self.assertEqual(nes["input_player1_btn_b"], str(ids["b"]))
        self.assertEqual(nes["input_player1_btn_r2"], str(render.UNMAPPED))  # b8: unused by the layout

    def test_only_systems_in_the_profile(self):
        out = self.rendered()
        self.assertNotIn(self.root / CFG / "n64/Mupen64Plus-Next/Mupen64Plus-Next.rmp", out.files)

    def test_game_remaps(self):
        out = self.rendered()
        # sf2 names its core and a layout: one file, for that core only.
        sf2 = self.remap(out, "arcade/FinalBurn Neo/sf2.rmp")
        self.assertEqual(sf2["input_player1_btn_b"], str(render.RETROPAD_IDS["y"]))  # six-button: y on b1
        self.assertNotIn(self.root / CFG / "arcade/MAME 2003-Plus/sf2.rmp", out.files)
        # galaga names no core: a file for each arcade core, starting from the system's map.
        for core in ("FinalBurn Neo", "MAME 2003-Plus"):
            galaga = self.remap(out, f"arcade/{core}/galaga.rmp")
            self.assertEqual(galaga["input_player1_btn_b"], str(render.RETROPAD_IDS["a"]))

    def test_cross_player_wiring_is_left_unmapped_with_a_warning(self):
        prof = example_profile()
        prof["controls"]["wiring"] = {"cb1.p1.b8": "p2.b1"}
        out = self.rendered(prof)
        nes = self.remap(out, "nes/FCEUmm/FCEUmm.rmp")
        self.assertEqual(nes["input_player1_btn_r2"], str(render.UNMAPPED))
        self.assertTrue(any("cb1.p1.b8" in w for w in out.warnings))

    def test_rewired_input_moves_the_button(self):
        # The example wires b7 to coin: the gamepad's b7 bind (l2) now drives select, like coin.
        nes = self.remap(self.rendered(), "nes/FCEUmm/FCEUmm.rmp")
        self.assertEqual(nes["input_player1_btn_l2"], str(render.RETROPAD_IDS["select"]))
        self.assertEqual(nes["input_player1_btn_select"], str(render.RETROPAD_IDS["select"]))

    def test_same_level_conflict_warns(self):
        prof = example_profile()
        prof["controls"]["systems"]["nes"] = {"a": "p1.b1", "b": "p1.b1"}
        out = self.rendered(prof)
        self.assertTrue(any("drives both" in w for w in out.warnings))

    def test_missing_layout_warns(self):
        prof = example_profile()
        prof["controls"]["systems"]["nes"] = {"layout": "nope"}
        out = self.rendered(prof)
        self.assertTrue(any("'nope'" in w for w in out.warnings))


class HotkeysShaders(CabinetTest):
    def setUp(self):
        super().setUp()
        self.install_defaults()

    def test_hotkeys_in_every_core_override(self):
        out = render.render(example_profile(), Defaults.load(self.paths), self.paths, [])
        cfg = lines(out.files[self.root / CFG / "all/retroarch/config/Snes9x/Snes9x.cfg"])
        # profile: enable=p1.coin -> wired from cb1.p1.coin and (rewired) cb1.p1.b7; first input by name.
        self.assertEqual(cfg["input_enable_hotkey_btn"], "6")
        self.assertEqual(cfg["input_exit_emulator_btn"], "11")
        self.assertEqual(cfg["input_menu_toggle_btn"], "0")  # the release default, kept

    def test_hotkey_on_a_direction_uses_the_axis(self):
        prof = example_profile()
        prof["controls"]["hotkeys"]["reset"] = "p1.up"
        out = render.render(prof, Defaults.load(self.paths), self.paths, [])
        cfg = lines(out.files[self.root / CFG / "all/retroarch/config/FCEUmm/FCEUmm.cfg"])
        self.assertEqual(cfg["input_reset_axis"], "-1")

    def test_player_two_hotkey_is_left_out(self):
        prof = example_profile()
        prof["controls"]["hotkeys"]["pause"] = "p2.b1"
        out = render.render(prof, Defaults.load(self.paths), self.paths, [])
        self.assertNotIn("input_pause_toggle_btn", out.files[self.root / CFG / "all/retroarch/config/FCEUmm/FCEUmm.cfg"])
        self.assertTrue(any("hotkey pause" in w for w in out.warnings))

    def test_shader_presets(self):
        out = render.render(example_profile(), Defaults.load(self.paths), self.paths, [])
        preset = out.files[self.root / CFG / "all/retroarch/config/FinalBurn Neo/FinalBurn Neo.glslp"]
        self.assertIn('#reference "/usr/share/arcade/shaders/crt-pi.glslp"', preset)
        self.assertNotIn(self.root / CFG / "all/retroarch/config/mGBA/mGBA.glslp", out.files)  # "none"

    def test_unknown_shader_warns(self):
        prof = example_profile()
        prof["video"]["shader"]["nes"] = "missing"
        out = render.render(prof, Defaults.load(self.paths), self.paths, [])
        self.assertTrue(any("'missing'" in w for w in out.warnings))


class Runcommand(CabinetTest):
    def test_clean_name_is_runcommands(self):
        self.assertEqual(render.clean_name("arcade_Street Fighter II (World).v2"), "arcade_StreetFighterIIWorldv2")
        self.assertEqual(render.clean_name("nes_a/b"), "nes_a_b")

    def test_per_rom_lines_keep_runcommands_own(self):
        self.install_defaults()
        self.write(f"{CFG}/all/emulators.cfg",
                   'nes_mario = "lr-nestopia"\narcade_old = "lr-fbneo"\narcade_sf2 = "lr-mame2003-plus"\n')
        out = render.render(example_profile(), Defaults.load(self.paths), self.paths, ["arcade_old"])
        text = out.files[self.root / CFG / "all/emulators.cfg"]
        self.assertEqual(text, 'nes_mario = "lr-nestopia"\narcade_sf2 = "lr-fbneo"\n')
        self.assertEqual(out.emulator_keys, ["arcade_sf2"])
        self.assertIn(self.root / CFG / "all/emulators.cfg", out.shared)

    def test_no_file_when_nothing_to_say(self):
        prof = example_profile()
        del prof["controls"]["games"]
        out = render.render(prof, None, self.paths, [])
        self.assertNotIn(self.root / CFG / "all/emulators.cfg", out.files)


class Theme(CabinetTest):
    def test_sets_only_the_theme_line(self):
        self.install_defaults()
        self.write(f"{CFG}/all/emulationstation/es_settings.cfg",
                   '<?xml version="1.0"?>\n<bool name="ShowHelpPrompts" value="true" />\n'
                   '<string name="ThemeSet" value="simple" />\n')
        out = render.render(example_profile(), Defaults.load(self.paths), self.paths, [])
        text = out.files[self.root / CFG / "all/emulationstation/es_settings.cfg"]
        self.assertEqual(text, '<?xml version="1.0"?>\n<bool name="ShowHelpPrompts" value="true" />\n'
                               '<string name="ThemeSet" value="carbon-2021" />\n')
        self.assertTrue(out.frontend_settings_changed)

    def test_new_settings_file(self):
        self.assertEqual(render.set_es_string(None, "ThemeSet", "carbon"),
                         '<?xml version="1.0"?>\n<string name="ThemeSet" value="carbon" />\n')

    def test_no_defaults_skips_controls_with_a_warning(self):
        out = render.render(example_profile(), None, self.paths, [])
        self.assertTrue(any("no release defaults" in w for w in out.warnings))
        self.assertFalse(any(str(p).endswith(".rmp") for p in out.files))


if __name__ == "__main__":
    unittest.main()
