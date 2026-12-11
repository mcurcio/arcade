import contextlib
import io
import unittest

from arcade_agent import cli
from tests.helpers import REPO, CabinetTest, example_profile


def run(*argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = cli.main(list(argv))
    return code, out.getvalue(), err.getvalue()


class CheckProfile(CabinetTest):
    def test_example_is_valid(self):
        code, out, _ = run("check-profile", str(REPO / "examples" / "profile.example.json"))
        self.assertEqual(code, 0)
        self.assertIn("ok: release v0.1.0", out)

    def test_invalid(self):
        code, out, _ = run("check-profile", str(REPO / "schema/tests/invalid/unknown-system.json"))
        self.assertEqual(code, 1)
        self.assertIn("dreamcast", out)

    def test_default_is_arcade_conf(self):
        self.write("boot/firmware/profile.json", example_profile())
        code, _, _ = run("--root", str(self.root), "check-profile")
        self.assertEqual(code, 0)

    def test_missing_file(self):
        code, _, err = run("check-profile", str(self.root / "missing.json"))
        self.assertEqual(code, 1)
        self.assertIn("missing.json", err)


class RenderDryRun(CabinetTest):
    def test_lists_files_and_writes_nothing(self):
        self.install_defaults()
        self.write("boot/firmware/profile.json", example_profile())
        before = sorted(p for p in self.root.rglob("*"))
        code, out, _ = run("--root", str(self.root), "render", "--dry-run", "--contents")
        self.assertEqual(code, 0)
        self.assertIn("=== create /opt/retropie/configs/snes/Snes9x/Snes9x.rmp", out)
        self.assertIn("=== create /etc/systemd/system/home-arcade-RetroPie-roms.mount", out)
        self.assertIn('input_player1_btn_b = "1"', out)
        self.assertEqual(sorted(p for p in self.root.rglob("*")), before)

    def test_requires_dry_run(self):
        code, _, err = run("--root", str(self.root), "render")
        self.assertEqual(code, 2)


if __name__ == "__main__":
    unittest.main()
