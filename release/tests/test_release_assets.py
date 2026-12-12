"""Tests for release/release-assets.py (docs/release.md#release-assets): gathering a release's assets
with the schema and SHA256SUMS, and checking them at a (fake) release URL.

    python3 -I -m unittest discover -s release/tests -v
"""

from __future__ import annotations

import hashlib
import importlib.util
import io
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

RELEASE = Path(__file__).resolve().parent.parent
ROOT = RELEASE.parent

spec = importlib.util.spec_from_file_location("release_assets", RELEASE / "release-assets.py")
ra = importlib.util.module_from_spec(spec)
sys.modules["release_assets"] = ra
spec.loader.exec_module(ra)

VERSION = "1.2.3"


class GatherTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        self.repo, self.key, self.image = (self.tmp / n for n in ("apt-repo", "apt-pubkey", "image"))
        for d, files in ((self.repo, {"InRelease": b"signed", "arcade_1.2.3_all.deb": b"deb"}),
                         (self.key, {"arcade-archive-keyring.gpg": b"key"}),
                         (self.image, {f"arcade-base-{VERSION}.img.xz": b"img"})):
            d.mkdir()
            for name, body in files.items():
                (d / name).write_bytes(body)
        self.out = self.tmp / "assets"

    def gather(self, *extra: Path) -> None:
        ra.gather(self.out, VERSION, [self.repo, self.key, self.image, *extra])

    def test_assets_are_flat_with_the_schema_and_sums(self) -> None:
        self.gather()
        names = sorted(p.name for p in self.out.iterdir())
        self.assertEqual(names, sorted(["InRelease", "arcade_1.2.3_all.deb", "arcade-archive-keyring.gpg",
                                        f"arcade-base-{VERSION}.img.xz", "profile.schema.json", "SHA256SUMS"]))
        self.assertEqual((self.out / "profile.schema.json").read_bytes(), (ROOT / "schema/profile.schema.json").read_bytes())
        sums = ra.parse_sums((self.out / "SHA256SUMS").read_text())
        self.assertEqual(set(sums), set(names) - {"SHA256SUMS"})

    def test_sums_are_sha256sums_format(self) -> None:
        self.gather()
        if shutil.which("sha256sum") is None:
            raise AssertionError("this test needs sha256sum (coreutils)")
        result = subprocess.run(["sha256sum", "--check", "--strict", "SHA256SUMS"], cwd=self.out,
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(ra.sums_text(self.out), (self.out / "SHA256SUMS").read_text())

    def test_a_name_twice_fails(self) -> None:
        other = self.tmp / "other"
        other.mkdir()
        (other / "InRelease").write_bytes(b"x")
        with self.assertRaisesRegex(ra.AssetError, "two sources hold InRelease"):
            self.gather(other)

    def test_an_artifact_may_not_bring_its_own_schema_or_sums(self) -> None:
        for name in ("SHA256SUMS", "profile.schema.json"):
            with self.subTest(name):
                other = self.tmp / f"other-{name}"
                other.mkdir()
                (other / name).write_bytes(b"x")
                shutil.rmtree(self.out, ignore_errors=True)
                with self.assertRaisesRegex(ra.AssetError, "two sources"):
                    self.gather(other)

    def test_the_image_and_the_repository_must_be_there(self) -> None:
        (self.image / f"arcade-base-{VERSION}.img.xz").unlink()
        with self.assertRaisesRegex(ra.AssetError, "arcade-base-1.2.3.img.xz"):
            self.gather()

    def test_a_name_github_would_change_fails(self) -> None:
        (self.repo / "arcade_1.2.3~x_all.deb").write_bytes(b"x")
        with self.assertRaisesRegex(ra.AssetError, "rename"):
            self.gather()

    def test_the_bundled_schema_must_be_the_contract(self) -> None:
        bundled = self.tmp / "bundled.json"
        bundled.write_text("{}")
        with self.assertRaisesRegex(ra.AssetError, "is not"):
            ra.gather(self.out, VERSION, [self.repo, self.key, self.image], bundled=bundled)


class VerifyTest(unittest.TestCase):
    BASE = "https://example.invalid/releases/download/v1.2.3/"

    def setUp(self) -> None:
        schema = (ROOT / "schema/profile.schema.json").read_bytes()
        self.files = {"InRelease": b"signed", "a.deb": b"deb", "profile.schema.json": schema}
        self.files["SHA256SUMS"] = "".join(f"{hashlib.sha256(b).hexdigest()}  {n}\n"
                                           for n, b in sorted(self.files.items())).encode()

    def opener(self, url: str):
        name = url.removeprefix(self.BASE)
        if name not in self.files:
            raise OSError(f"404 {name}")
        return io.BytesIO(self.files[name])

    def verify(self, names: list[str] | None = None) -> list[str]:
        release = {"assets": [{"name": n} for n in (names if names is not None else self.files)]}
        return ra.verify(self.BASE, release, self.opener)

    def test_a_release_that_matches(self) -> None:
        self.assertEqual(self.verify(), [])

    def test_a_changed_asset_fails(self) -> None:
        self.files["a.deb"] = b"other"
        self.assertEqual(len(self.verify()), 1)

    def test_an_unlisted_or_missing_asset_fails(self) -> None:
        self.assertIn("extra.bin is an asset that SHA256SUMS does not list", self.verify([*self.files, "extra.bin"]))
        self.assertIn("SHA256SUMS lists a.deb, which is not an asset",
                      self.verify([n for n in self.files if n != "a.deb"]))
        self.assertEqual(self.verify(["InRelease"]), ["the release has no SHA256SUMS asset"])

    def test_another_schema_fails(self) -> None:
        self.files["profile.schema.json"] = b"{}"
        self.files["SHA256SUMS"] = "".join(f"{hashlib.sha256(b).hexdigest()}  {n}\n" for n, b in
                                           sorted(self.files.items()) if n != "SHA256SUMS").encode()
        self.assertEqual(len(self.verify()), 1)
        self.assertIn("not this checkout's", self.verify()[0])

    def test_sums_must_be_sha256sums_lines(self) -> None:
        with self.assertRaises(ra.AssetError):
            ra.parse_sums("abc  x\n")


if __name__ == "__main__":
    unittest.main()
