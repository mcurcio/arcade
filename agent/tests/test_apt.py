import unittest
from pathlib import Path

from arcade_agent import apt
from arcade_agent.system import Result
from tests.helpers import URI, CabinetTest, FakeRunner, packages_index

REPO_V1 = {"arcade": "1.4.0", "arcade-agent": "1.4.0", "arcade-defaults": "1.4.0", "arcade-retroarch": "1.4.0",
           "arcade-lr-fceumm": "2.0+arcade1", "arcade-lr-snes9x": "1.62+arcade1", "arcade-lr-fbneo": "1.0+arcade3",
           "arcade-lr-mame2003-plus": "0.2+arcade1"}


class Source(unittest.TestCase):
    def test_flat_repository_signed_by_the_keyring(self):
        text = apt.source_text("v1.4.0", "/usr/share/keyrings/arcade-archive-keyring.gpg")
        self.assertIn("URIs: https://github.com/mcurcio/arcade/releases/download/v1.4.0/\n", text)
        self.assertIn("Suites: ./\n", text)
        self.assertNotIn("Components", text)
        self.assertIn("Signed-By: /usr/share/keyrings/arcade-archive-keyring.gpg\n", text)

    def test_refuses_a_non_tag(self):
        with self.assertRaises(ValueError):
            apt.source_text("v1.4.0/../../evil", "/k.gpg")


class Parse(unittest.TestCase):
    def test_packages_highest_version_wins(self):
        text = packages_index({"arcade": "1.0.0"}) + "\n" + packages_index({"arcade": "1.0.0~pr1.1"})
        self.assertEqual(apt.parse_packages(text), {"arcade": "1.0.0"})

    def test_installed_counts_installed_and_half_configured(self):
        text = "arcade\t1.0\tii \narcade-lr-snes9x\t1.6\trc \narcade-agent\t1.0\tiF \narcade-x\t\tun \n"
        self.assertEqual(apt.parse_installed(text), {"arcade": "1.0", "arcade-agent": "1.0"})


class Plan(unittest.TestCase):
    def test_first_install(self):
        plan = apt.plan_packages("v1.4.0", REPO_V1, {"arcade-agent": "1.4.0"}, ["nes", "arcade"])
        self.assertEqual(plan.install, [("arcade", "1.4.0"), ("arcade-lr-fbneo", "1.0+arcade3"),
                                        ("arcade-lr-fceumm", "2.0+arcade1"), ("arcade-lr-mame2003-plus", "0.2+arcade1")])
        self.assertEqual(plan.remove, [])
        self.assertFalse(plan.downgrade)

    def test_nothing_to_do(self):
        installed = {n: REPO_V1[n] for n in ("arcade", "arcade-agent", "arcade-defaults", "arcade-lr-fceumm")}
        self.assertTrue(apt.plan_packages("v1.4.0", REPO_V1, installed, ["nes"]).empty)

    def test_removes_cores_of_systems_no_longer_listed(self):
        installed = {"arcade": "1.4.0", "arcade-lr-fceumm": "2.0+arcade1", "arcade-lr-snes9x": "1.62+arcade1",
                     "retroarch-other": "1"}
        plan = apt.plan_packages("v1.4.0", REPO_V1, installed, ["nes"])
        self.assertEqual(plan.remove, ["arcade-lr-snes9x"])
        self.assertEqual(plan.install, [])

    def test_downgrade_only_to_the_named_release(self):
        older = {"arcade": "1.3.0", "arcade-agent": "1.3.0", "arcade-defaults": "1.3.0", "arcade-lr-fceumm": "2.0+arcade1"}
        installed = {"arcade": "1.4.0", "arcade-agent": "1.4.0", "arcade-defaults": "1.4.0",
                     "arcade-retroarch": "1.4.0", "arcade-lr-fceumm": "2.0+arcade1"}
        plan = apt.plan_packages("v1.3.0", older, installed, ["nes"])
        self.assertTrue(plan.downgrade)
        # Every version named is the release repository's; arcade-retroarch is not in that release, so
        # it is left to apt's dependency resolution rather than guessed.
        self.assertEqual(plan.install, [("arcade", "1.3.0"), ("arcade-agent", "1.3.0"), ("arcade-defaults", "1.3.0")])

    def test_preview_release(self):
        repo = {"arcade": "0.1.0~pr12.34", "arcade-lr-fceumm": "2.0+arcade1"}
        plan = apt.plan_packages("v0.1.0-pr.12.34", repo, {}, ["nes"])
        self.assertIn(("arcade", "0.1.0~pr12.34"), plan.install)

    def test_repository_without_the_release_version_is_refused(self):
        with self.assertRaises(apt.PlanError):
            apt.plan_packages("v1.5.0", REPO_V1, {}, ["nes"])

    def test_repository_without_a_core_is_refused(self):
        with self.assertRaises(apt.PlanError):
            apt.plan_packages("v1.4.0", REPO_V1, {}, ["psx"])

    def test_never_names_foreign_packages(self):
        repo = dict(REPO_V1, **{"libc6": "9", "evil": "1"})
        plan = apt.plan_packages("v1.4.0", repo, {"libc6": "1", "evil": "0"}, ["nes"])
        named = [n for n, _ in plan.install] + plan.remove
        self.assertTrue(all(apt.OWN_PACKAGE.match(n) for n in named), named)


class Runner(CabinetTest):
    def test_repo_index_reads_only_the_named_release(self):
        runner = FakeRunner()
        runner.on(["apt-get", "indextargets"], Result(0, (
            f"{URI.format(tag='v1.4.0')}\t/var/lib/apt/lists/a_Packages\n"
            "http://deb.debian.org/debian/\t/var/lib/apt/lists/debian_Packages\n")))
        runner.on(["/usr/lib/apt/apt-helper", "cat-file"],
                  lambda argv, cwd: Result(0, packages_index({"arcade": "1.4.0"}) if argv[-1].endswith("a_Packages")
                                           else packages_index({"arcade": "6.6.6"})))
        index = apt.Apt(runner, self.paths).repo_index("v1.4.0")
        self.assertEqual(index, {"arcade": "1.4.0"})

    def test_repo_index_missing_is_an_error(self):
        runner = FakeRunner()
        runner.on(["apt-get", "indextargets"], Result(0, ""))
        with self.assertRaises(apt.PlanError):
            apt.Apt(runner, self.paths).repo_index("v1.4.0")

    def test_execute(self):
        runner = FakeRunner()
        plan = apt.PackagePlan(install=[("arcade", "1.3.0")], remove=["arcade-lr-snes9x"], downgrade=True)
        apt.Apt(runner, self.paths).execute(plan)
        install, remove = runner.calls
        self.assertIn("--allow-downgrades", install)
        self.assertEqual(install[-1], "arcade=1.3.0")
        self.assertIn("Dpkg::Options::=--force-confold", install)
        self.assertEqual(remove[-1], "arcade-lr-snes9x")

    def test_no_allow_downgrades_without_a_downgrade(self):
        runner = FakeRunner()
        apt.Apt(runner, self.paths).execute(apt.PackagePlan(install=[("arcade", "1.4.0")]))
        self.assertNotIn("--allow-downgrades", runner.calls[0])

    def test_release_schema_uses_a_private_apt_state(self):
        runner = FakeRunner()

        def download(argv, cwd):
            Path(cwd, "arcade-defaults_1.5.0_all.deb").write_bytes(b"deb")
            return Result(0)

        def extract(argv, cwd):
            target = Path(argv[-1]) / "usr/share/arcade"
            target.mkdir(parents=True)
            (target / "profile.schema.json").write_text('{"type": "object"}')
            return Result(0)

        runner.on(["apt-get", "download"], download)
        runner.on(["dpkg-deb", "-x"], extract)
        text = apt.Apt(runner, self.paths).release_schema("v1.5.0")
        self.assertEqual(text, '{"type": "object"}')
        update = runner.calls[0]
        self.assertIn("update", update)
        self.assertTrue(any(a.startswith("Dir::State::Lists=") and "/var/lib" not in a for a in update))
        self.assertTrue(any(a.startswith("Dir::Etc::SourceList=") for a in update))
        self.assertIn("arcade-defaults=1.5.0", runner.calls[1])
        self.assertFalse(self.paths.apt_source.exists())  # the cabinet's own source is untouched


if __name__ == "__main__":
    unittest.main()
