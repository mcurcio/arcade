"""Tests for the release scripts (docs/release.md#testing).

The repository scripts run for real on dummy .deb files: dpkg-deb builds them, apt-ftparchive indexes
them, gpg signs and gpgv checks. A missing tool fails the test, naming the tool, rather than skipping.

    python3 -I -m unittest discover -s release/tests -v
"""

from __future__ import annotations

import gzip
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

RELEASE = Path(__file__).resolve().parent.parent
ROOT = RELEASE.parent
sys.path.insert(0, str(RELEASE))

import version  # noqa: E402

TOOLS = ["dpkg-deb", "apt-ftparchive", "gpg", "gpgv", "gzip", "curl", "jq", "bash"]


def require_tools() -> None:
    missing = [t for t in TOOLS if shutil.which(t) is None]
    if missing:
        raise AssertionError(f"these tests need {', '.join(missing)} (apt-utils has apt-ftparchive)")


def run(*args: str | Path, env: dict[str, str] | None = None, check: bool = True) -> subprocess.CompletedProcess[str]:
    full_env = {k: v for k, v in os.environ.items() if k != "APT_SIGNING_KEY"}
    full_env.update(env or {})
    result = subprocess.run([str(a) for a in args], capture_output=True, text=True, env=full_env)
    if check and result.returncode != 0:
        raise AssertionError(f"{args} failed ({result.returncode}):\n{result.stdout}\n{result.stderr}")
    return result


def gnupg_home(parent: Path) -> dict[str, str]:
    """An environment with its own GnuPG home under parent, its agent stopped at cleanup by the caller."""
    home = Path(tempfile.mkdtemp(dir=parent))
    home.chmod(0o700)
    return {"GNUPGHOME": str(home)}


def fingerprints(path: Path) -> list[str]:
    """The primary keys' fingerprints in a key file, compared rather than its export bytes."""
    shown = run("gpg", "--batch", "--with-colons", "--show-keys", path).stdout.splitlines()
    return [line.split(":")[9] for prev, line in zip([""] + shown, shown) if line.startswith("fpr:") and prev.startswith("pub:")]


def new_secret_key(parent: Path) -> tuple[str, str]:
    """A throwaway armored secret key, as APT_SIGNING_KEY holds the stable one, and its fingerprint."""
    env = gnupg_home(parent)
    try:
        run("gpg", "--batch", "--passphrase", "", "--quick-gen-key", "test key", "ed25519", "sign", "never", env=env)
        secret = run("gpg", "--batch", "--armor", "--export-secret-keys", env=env).stdout
        listed = run("gpg", "--batch", "--with-colons", "--list-keys", env=env).stdout
    finally:
        run("gpgconf", "--kill", "all", env=env, check=False)
    return secret, next(line.split(":")[9] for line in listed.splitlines() if line.startswith("fpr:"))


def decrypt_handoff(parent: Path, handoff: Path, passphrase: str) -> subprocess.CompletedProcess[str]:
    """What the repository job does with the key job's handoff (docs/release.md#the-ephemeral-key-handoff)."""
    env = gnupg_home(parent)
    try:
        return run("gpg", "--batch", "--quiet", "--pinentry-mode", "loopback", "--passphrase", passphrase,
                   "--decrypt", handoff, env=env, check=False)
    finally:
        run("gpgconf", "--kill", "all", env=env, check=False)


def secret_fingerprints(parent: Path, armored: str) -> list[str]:
    env = gnupg_home(parent)
    try:
        listed = subprocess.run(["gpg", "--batch", "--with-colons", "--import-options", "show-only", "--import"],
                                input=armored, capture_output=True, text=True, env={**os.environ, **env}, check=True)
    finally:
        run("gpgconf", "--kill", "all", env=env, check=False)
    lines = listed.stdout.splitlines()
    return [line.split(":")[9] for prev, line in zip([""] + lines, lines) if line.startswith("fpr:") and prev.startswith("sec:")]


def has_secret_packets(path: Path) -> bool:
    return ":secret key packet:" in run("gpg", "--batch", "--list-packets", path).stdout


def build_deb(out: Path, package: str, deb_version: str, arch: str, payload: str = "") -> Path:
    root = Path(tempfile.mkdtemp(dir=out.parent))
    (root / "DEBIAN").mkdir()
    (root / "DEBIAN" / "control").write_text(
        f"Package: {package}\nVersion: {deb_version}\nArchitecture: {arch}\n"
        "Maintainer: arcade tests <tests@example.com>\nDescription: a dummy package for the release tests\n"
    )
    (root / "usr" / "share" / package).mkdir(parents=True)
    (root / "usr" / "share" / package / "payload").write_text(payload or package)
    out.mkdir(parents=True, exist_ok=True)
    deb = out / f"{package}_{deb_version}_{arch}.deb"
    run("dpkg-deb", "--root-owner-group", "--build", root, deb)
    shutil.rmtree(root)
    return deb


class VersionTest(unittest.TestCase):
    def test_tags_map_to_debian_versions(self) -> None:
        # docs/profile.md#release-tags-and-package-versions
        self.assertEqual(version.from_tag("v1.4.0"), version.Version("v1.4.0", "1.4.0", "1.4.0"))
        self.assertEqual(
            version.from_tag("v0.1.0-pr.12.34"), version.Version("v0.1.0-pr.12.34", "0.1.0-pr.12.34", "0.1.0~pr12.34")
        )

    def test_preview_and_release(self) -> None:
        self.assertEqual(version.preview(12, 34).debian, "0.1.0~pr12.34")
        self.assertEqual(version.preview(12, 34).tag, "v0.1.0-pr.12.34")
        self.assertEqual(version.release("2.3.4").tag, "v2.3.4")
        for bad in ("v2.3.4", "2.3", "02.3.4", "2.3.4-rc.1"):
            with self.assertRaises(version.VersionError, msg=bad):
                version.release(bad)
        with self.assertRaises(version.VersionError):
            version.preview(0, 1)

    def test_tag_pattern_is_the_schemas(self) -> None:
        schema = json.loads((ROOT / "schema" / "profile.schema.json").read_text())
        pattern = re.compile(schema["properties"]["release"]["pattern"])
        samples = [
            "v1.4.0", "v0.1.0-pr.12.34", "v0.0.0", "v10.20.30-pr.1.1", "1.4.0", "v1.4", "v01.4.0",
            "v1.4.0-pr.0.1", "v1.4.0-pr.1", "v1.4.0-rc.1", "v1.4.0-pr.12.34 ", "v1.4.0-pr.12.034",
        ]
        for sample in samples:
            self.assertEqual(bool(pattern.search(sample)), bool(version.TAG.fullmatch(sample)), sample)

    def test_previews_sort_below_their_release(self) -> None:
        if shutil.which("dpkg") is None:
            raise AssertionError("this test needs dpkg")
        lower = version.preview(12, 34).debian
        run("dpkg", "--compare-versions", lower, "lt", "0.1.0")
        run("dpkg", "--compare-versions", lower, "lt", version.preview(12, 35).debian)
        run("dpkg", "--compare-versions", version.preview(9, 99).debian, "lt", lower)

    def test_cli_prints_github_outputs(self) -> None:
        out = run(sys.executable, "-I", RELEASE / "version.py", "preview", "--pr", "7", "--run", "8").stdout
        self.assertEqual(out, "tag=v0.1.0-pr.7.8\nplain=0.1.0-pr.7.8\ndebian=0.1.0~pr7.8\n")
        self.assertEqual(run(sys.executable, "-I", RELEASE / "version.py", "tag", "v1.4", check=False).returncode, 2)


class MakeKeyTest(unittest.TestCase):
    """make-key.sh: the run's public key, and on a pull request the encrypted handoff (docs/release.md#signing)."""

    def setUp(self) -> None:
        require_tools()
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.pub, self.handoff = self.tmp / "pub", self.tmp / "handoff" / "apt-key-handoff.gpg"

    def test_an_ephemeral_key_leaves_only_encrypted(self) -> None:
        out = run(RELEASE / "make-key.sh", self.pub, "--handoff", self.handoff,
                  env={"APT_KEY_HANDOFF_PASS": "correct horse"}).stdout
        self.assertIn("ephemeral key", out)
        [fpr] = fingerprints(self.pub / "arcade-archive-keyring.gpg")
        self.assertEqual(fingerprints(self.pub / "arcade-archive-keyring.asc"), [fpr])
        for name in ("arcade-archive-keyring.asc", "arcade-archive-keyring.gpg"):
            self.assertFalse(has_secret_packets(self.pub / name), name)
        self.assertNotIn(b"PRIVATE KEY", self.handoff.read_bytes())
        decrypted = decrypt_handoff(self.tmp, self.handoff, "correct horse")
        self.assertEqual(decrypted.returncode, 0, decrypted.stderr)
        self.assertEqual(secret_fingerprints(self.tmp, decrypted.stdout), [fpr])
        self.assertNotEqual(decrypt_handoff(self.tmp, self.handoff, "wrong").returncode, 0)

    def test_a_handoff_needs_a_passphrase(self) -> None:
        result = run(RELEASE / "make-key.sh", self.pub, "--handoff", self.handoff, check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("needs APT_KEY_HANDOFF_PASS", result.stderr)
        self.assertFalse(self.handoff.exists())

    def test_the_stable_key_exports_its_public_half_only(self) -> None:
        secret, fpr = new_secret_key(self.tmp)
        out = run(RELEASE / "make-key.sh", self.pub, env={"APT_SIGNING_KEY": secret}).stdout
        self.assertIn("public half of APT_SIGNING_KEY", out)
        for name in ("arcade-archive-keyring.asc", "arcade-archive-keyring.gpg"):
            self.assertEqual(fingerprints(self.pub / name), [fpr], name)
            self.assertFalse(has_secret_packets(self.pub / name), name)

    def test_the_stable_key_is_never_handed_off(self) -> None:
        secret, _ = new_secret_key(self.tmp)
        result = run(RELEASE / "make-key.sh", self.pub, "--handoff", self.handoff,
                     env={"APT_SIGNING_KEY": secret, "APT_KEY_HANDOFF_PASS": "x"}, check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("--handoff is refused", result.stderr)
        self.assertFalse(self.handoff.exists())


class RepositoryTest(unittest.TestCase):
    """assemble-repo.sh, sign-repo.sh and verify-repo.sh on dummy packages."""

    def setUp(self) -> None:
        require_tools()
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.debian = "0.1.0~pr12.34"
        a, b = self.tmp / "debs-agent", self.tmp / "debs-emulators"
        build_deb(a, "arcade-agent", self.debian, "all")
        build_deb(a, "arcade-controlblock", self.debian, "arm64")
        build_deb(b, "arcade-lr-fceumm", "1.2.3+arcade1", "arm64")
        self.repo, self.pub = self.tmp / "repo", self.tmp / "pub"

    def assemble(self, *dirs: Path, check: bool = True) -> subprocess.CompletedProcess[str]:
        dirs = dirs or (self.tmp / "debs-agent", self.tmp / "debs-emulators")
        return run(RELEASE / "assemble-repo.sh", self.debian, self.repo, *dirs, check=check)

    def ephemeral_key(self, pub: Path) -> str:
        """A pull request's key: make-key.sh's handoff, decrypted as the repository job does."""
        handoff = self.tmp / f"{pub.name}-handoff.gpg"
        run(RELEASE / "make-key.sh", pub, "--handoff", handoff, env={"APT_KEY_HANDOFF_PASS": "pass"})
        decrypted = decrypt_handoff(self.tmp, handoff, "pass")
        self.assertEqual(decrypted.returncode, 0, decrypted.stderr)
        return decrypted.stdout

    def sign(self, key: str | None = None, pub: Path | None = None,
             check: bool = True) -> subprocess.CompletedProcess[str]:
        pub = pub or self.pub
        if key is None:
            key = self.ephemeral_key(pub)
        return run(RELEASE / "sign-repo.sh", self.repo, pub, env={"APT_SIGNING_KEY": key}, check=check)

    def verify(self, keyring: Path | None = None, check: bool = True) -> subprocess.CompletedProcess[str]:
        return run(RELEASE / "verify-repo.sh", self.repo, keyring or self.pub / "arcade-archive-keyring.gpg", check=check)

    def test_assembled_signed_and_verified(self) -> None:
        self.assemble()
        self.assertIn("signing with APT_SIGNING_KEY", self.sign().stdout)
        names = sorted(p.name for p in self.repo.iterdir())
        self.assertEqual(
            names,
            [
                "InRelease", "Packages", "Packages.gz", "Release", "Release.gpg",
                "arcade-agent_0.1.0.pr12.34_all.deb", "arcade-controlblock_0.1.0.pr12.34_arm64.deb",
                "arcade-lr-fceumm_1.2.3.arcade1_arm64.deb",
            ],
        )
        # Every file is an asset name GitHub keeps as given (docs/release.md#asset-names).
        for name in names:
            self.assertRegex(name, r"^[A-Za-z0-9._-]+$")
        packages = (self.repo / "Packages").read_text()
        self.assertEqual(gzip.decompress((self.repo / "Packages.gz").read_bytes()).decode(), packages)
        self.assertIn("Filename: arcade-lr-fceumm_1.2.3.arcade1_arm64.deb\n", packages)
        self.assertIn("Version: 1.2.3+arcade1\n", packages)
        self.assertNotIn("Filename: ./", packages)
        release = (self.repo / "Release").read_text()
        self.assertIn(f"Version: {self.debian}\n", release)
        self.assertIn("Origin: arcade\n", release)
        self.assertIn("-----BEGIN PGP SIGNATURE-----", (self.repo / "Release.gpg").read_text())
        self.assertTrue((self.pub / "arcade-archive-keyring.asc").read_text().startswith("-----BEGIN PGP PUBLIC KEY BLOCK"))
        self.assertIn("3 packages match", self.verify().stdout)
        # The armored key works as well, and so does a file:// URL.
        self.verify(self.pub / "arcade-archive-keyring.asc")
        run(RELEASE / "verify-repo.sh", f"file://{self.repo}", self.pub / "arcade-archive-keyring.gpg")

    def test_each_run_without_a_key_signs_with_its_own(self) -> None:
        self.assemble()
        self.sign()
        other = self.tmp / "other-pub"
        self.sign(pub=other)
        self.assertNotEqual(fingerprints(self.pub / "arcade-archive-keyring.gpg"),
                            fingerprints(other / "arcade-archive-keyring.gpg"))
        result = self.verify(check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("InRelease is not signed by the key", result.stderr)

    def test_signs_with_the_given_key(self) -> None:
        secret, fpr = new_secret_key(self.tmp)
        run(RELEASE / "make-key.sh", self.pub, env={"APT_SIGNING_KEY": secret})
        self.assemble()
        out = self.sign(secret).stdout
        self.assertIn("signing with APT_SIGNING_KEY", out)
        self.assertIn(fpr, out)
        # sign-repo.sh writes no key: apt-pubkey stays make-key.sh's, the given key's public half.
        for name in ("arcade-archive-keyring.asc", "arcade-archive-keyring.gpg"):
            self.assertEqual(fingerprints(self.pub / name), [fpr], name)
        self.verify()

    def test_refuses_to_sign_without_a_key(self) -> None:
        self.assemble()
        self.ephemeral_key(self.pub)
        result = run(RELEASE / "sign-repo.sh", self.repo, self.pub, check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("APT_SIGNING_KEY is not set", result.stderr)
        self.assertFalse((self.repo / "InRelease").exists())

    def test_refuses_a_key_that_is_not_the_runs(self) -> None:
        self.assemble()
        self.ephemeral_key(self.pub)
        secret, _ = new_secret_key(self.tmp)
        result = self.sign(secret, check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("the signing key is not this run's apt-pubkey", result.stderr)

    def test_a_tampered_package_fails(self) -> None:
        self.assemble()
        self.sign()
        deb = self.repo / "arcade-agent_0.1.0.pr12.34_all.deb"
        deb.write_bytes(deb.read_bytes() + b"x")
        result = self.verify(check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("arcade-agent_0.1.0.pr12.34_all.deb: size", result.stderr)

    def test_a_tampered_index_fails(self) -> None:
        self.assemble()
        self.sign()
        packages = self.repo / "Packages"
        packages.write_text(packages.read_text().replace("arcade tests", "arcade fakes"))
        result = self.verify(check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Packages: ", result.stderr)

    def test_a_missing_package_fails(self) -> None:
        self.assemble()
        self.sign()
        (self.repo / "arcade-lr-fceumm_1.2.3.arcade1_arm64.deb").unlink()
        result = self.verify(check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("cannot fetch", result.stderr)

    def test_the_same_package_twice_is_one_file(self) -> None:
        shutil.copytree(self.tmp / "debs-emulators", self.tmp / "debs-emulators-fceumm")
        self.assertIn("3 packages", self.assemble(*self.tmp.glob("debs-*")).stdout)

    def test_two_different_files_for_one_package_fail(self) -> None:
        build_deb(self.tmp / "debs-other", "arcade-lr-fceumm", "1.2.3+arcade1", "arm64", payload="different")
        result = self.assemble(*self.tmp.glob("debs-*"), check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("two different files are arcade-lr-fceumm_1.2.3+arcade1_arm64", result.stderr)

    def test_no_packages_fail(self) -> None:
        empty = self.tmp / "empty"
        empty.mkdir()
        result = self.assemble(empty, check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("no .deb files", result.stderr)


class NextVersionTest(unittest.TestCase):
    def test_writes_and_checks(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "next"
            run(RELEASE / "next-version.sh", "0.2.0", env={"NEXT_VERSION_FILE": str(out)})
            self.assertEqual(out.read_text(), "0.2.0\n")
            run(RELEASE / "next-version.sh", "0.2.0", env={"EXPECTED_VERSION": "0.2.0"})
            result = run(RELEASE / "next-version.sh", "0.3.0", env={"EXPECTED_VERSION": "0.2.0"}, check=False)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("this run built 0.2.0", result.stderr)

    def test_releaserc_calls_it_and_publishes_the_assets(self) -> None:
        config = json.loads((RELEASE / ".releaserc.json").read_text())
        self.assertEqual(config["branches"], ["main"])
        self.assertEqual(config["tagFormat"], "v${version}")
        plugins = {p[0]: p[1] for p in config["plugins"]}
        self.assertEqual(plugins["@semantic-release/exec"]["verifyReleaseCmd"], "./next-version.sh ${nextRelease.version}")
        self.assertEqual(plugins["@semantic-release/github"]["assets"], [{"path": "assets/*"}])
        package = json.loads((RELEASE / "package.json").read_text())
        for name, pin in package["devDependencies"].items():
            self.assertRegex(pin, r"^\d+\.\d+\.\d+$", f"{name} is not pinned exactly")


class BaselineTagTest(unittest.TestCase):
    """release/baseline-tag.sh: a local v0.0.0 on the root commit until main has a release."""

    def setUp(self) -> None:
        self.repo = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.repo, ignore_errors=True)
        self.git("init", "-q", "-b", "main")
        for n in (1, 2):
            self.git("commit", "-q", "--allow-empty", "-m", f"feat: {n}")

    def git(self, *args: str) -> str:
        env = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
               "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid", "GIT_CONFIG_GLOBAL": "/dev/null"}
        return run("git", "-C", self.repo, *args, env=env).stdout.strip()

    def baseline(self) -> str:
        return subprocess.run([str(RELEASE / "baseline-tag.sh")], cwd=self.repo, capture_output=True, text=True,
                              check=True).stdout

    def test_tags_the_root_commit_without_a_release(self) -> None:
        self.git("tag", "v0.1.0-pr.1.6")  # a prerelease tag is no release
        self.baseline()
        self.assertEqual(self.git("rev-list", "-n1", "v0.0.0"), self.git("rev-list", "--max-parents=0", "HEAD"))

    def test_does_nothing_once_a_release_exists(self) -> None:
        self.git("tag", "v0.1.0")
        self.assertIn("nothing to do", self.baseline())
        self.assertEqual(self.git("tag", "--list", "v0.0.0"), "")


if __name__ == "__main__":
    unittest.main()
