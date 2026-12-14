"""Tests for release/ci-plan.py and release/fetch-released-deb.py (docs/release.md#caches-and-proofs).

The GitHub API is a fake: a list of cache entries, each with its key, ref and creation time, filtered
by key prefix as GitHub filters it (and, unless a test says otherwise, ignoring the ref filter, so the
plan's own check of each entry's ref is what is proven).

    python3 -I -m unittest discover -s release/tests -v
"""

from __future__ import annotations

import hashlib
import importlib.util
import io
import json
import subprocess
import sys
import tempfile
import unittest
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

RELEASE = Path(__file__).resolve().parent.parent
ROOT = RELEASE.parent


def load(name: str, file: str):
    spec = importlib.util.spec_from_file_location(name, RELEASE / file)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


plan_mod = load("ci_plan", "ci-plan.py")
fetch_mod = load("fetch_released_deb", "fetch-released-deb.py")

PR_REF = "refs/pull/7/merge"
MAIN = "refs/heads/main"
TAG, ID, DEBIAN = "v0.1.0-pr.c0123456789ab", "0123456789ab", "0.1.0~prc0123456789ab"


class FakeAPI:
    def __init__(self, entries: list[tuple[str, str]], honour_ref: bool = False):
        # (key, ref), oldest first
        self.entries = [{"key": k, "ref": r, "created_at": f"2026-12-{i + 1:02d}T00:00:00Z"} for i, (k, r) in enumerate(entries)]
        self.honour_ref = honour_ref
        self.calls: list[dict] = []

    def __call__(self, path: str) -> dict:
        query = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(path).query))
        self.calls.append(query)
        items = [e for e in self.entries if e["key"].startswith(query["key"])]
        if self.honour_ref:
            items = [e for e in items if e["ref"] == query["ref"]]
        return {"actions_caches": list(reversed(items))}


def lookup(api: FakeAPI, refs: list[str] | None = None):
    return plan_mod.Lookup("o/r", refs or [PR_REF, MAIN], api)


class ScopeTest(unittest.TestCase):
    def test_scopes(self) -> None:
        self.assertEqual(plan_mod.scopes("pull_request", "refs/pull/7/merge", "7"), [PR_REF, MAIN])
        self.assertEqual(plan_mod.scopes("push", MAIN, ""), [MAIN])
        self.assertEqual(plan_mod.scopes("schedule", MAIN, ""), [MAIN])
        self.assertEqual(plan_mod.scopes("workflow_dispatch", "refs/heads/x", ""), ["refs/heads/x", MAIN])
        with self.assertRaises(plan_mod.PlanError):
            plan_mod.scopes("pull_request", "refs/pull/7/merge", "")


class LookupTest(unittest.TestCase):
    def test_asks_by_prefix_and_ref_and_takes_the_newest(self) -> None:
        api = FakeAPI([("k-1-1", MAIN), ("k-2-1", MAIN), ("k-3-2", MAIN)])
        self.assertEqual(lookup(api, [MAIN]).newest("k"), "k-3-2")
        self.assertEqual(api.calls[0]["ref"], MAIN)
        self.assertEqual(api.calls[0]["key"], "k")

    def test_never_takes_an_entry_of_another_scope(self) -> None:
        # A pull request's entry under main's key: main's plan must not choose it, even when the API
        # returns it (it would fail to restore on every rerun).
        api = FakeAPI([("k-1-1", MAIN), ("k-9-1", "refs/pull/99/merge")])
        self.assertEqual(lookup(api, [MAIN]).newest("k"), "k-1-1")
        self.assertEqual(lookup(FakeAPI([("k-9-1", "refs/pull/99/merge")]), [MAIN]).newest("k"), "")
        # Another pull request's entry is not this pull request's either.
        self.assertEqual(lookup(FakeAPI([("k-9-1", "refs/pull/99/merge")])).newest("k"), "")

    def test_own_scope_first_then_main(self) -> None:
        api = FakeAPI([("k-5-1", PR_REF), ("k-6-1", MAIN)])
        self.assertEqual(lookup(api).newest("k"), "k-5-1")
        self.assertEqual(lookup(FakeAPI([("k-6-1", MAIN)])).newest("k"), "k-6-1")

    def test_a_longer_key_is_not_a_match(self) -> None:
        api = FakeAPI([("k-extra-1-1", MAIN), ("k-1-1-1", MAIN), ("k", MAIN)])
        self.assertEqual(lookup(api, [MAIN]).newest("k"), "k")
        self.assertTrue(lookup(api, [MAIN]).exists("k-extra-1-1"))
        self.assertFalse(lookup(api, [MAIN]).exists("k-extra"))


class KeysTest(unittest.TestCase):
    def test_h_is_canonical(self) -> None:
        self.assertEqual(plan_mod.h({"b": 1, "a": [2]}), plan_mod.h({"a": [2], "b": 1}))
        self.assertRegex(plan_mod.h("x"), r"^[0-9a-f]{16}$")

    def test_tools_prefix_is_the_actions(self) -> None:
        data = (ROOT / "release/tools.Dockerfile").read_bytes()
        self.assertEqual(plan_mod.tools_prefix(), f"tools-v1-arm64-{hashlib.sha256(data).hexdigest()[:16]}")
        action = (ROOT / ".github/actions/tools-container/action.yml").read_text()
        self.assertIn("tools-v1-$(dpkg --print-architecture)-$(sha256sum release/tools.Dockerfile | cut -c1-16)", action)

    def test_trixie_has_one_home(self) -> None:
        self.assertRegex(plan_mod.trixie(), r"^debian:trixie-[0-9]+@sha256:[0-9a-f]{64}$")
        for workflow in (ROOT / ".github/workflows").glob("*.yml"):
            self.assertNotIn("debian:trixie-2", workflow.read_text(), workflow.name)

    def test_proofs_name_their_entries_and_their_code(self) -> None:
        a = plan_mod.proof_platform_install("debs-platform-v1-x-1-1")
        self.assertNotEqual(a, plan_mod.proof_platform_install("debs-platform-v1-x-2-1"))
        self.assertTrue(a.startswith("proof-v1-platform-install-"))
        r = plan_mod.proof_repo("a", "p", "s", DEBIAN)
        self.assertNotEqual(r, plan_mod.proof_repo("a", "p", "s2", DEBIAN))
        self.assertNotEqual(r, plan_mod.proof_repo("a", "p", "s", "1.0.0"))
        self.assertNotEqual(plan_mod.image_preview("a", TAG), plan_mod.image_preview("b", TAG))
        b = plan_mod.proof_image_boot("image-preview-v1-x-1-1")
        self.assertTrue(b.startswith("proof-v1-image-boot-"))
        self.assertNotEqual(b, plan_mod.proof_image_boot("image-preview-v1-x-2-1"))

    def test_the_boot_test_changes_its_proof_and_not_the_image(self) -> None:
        # The boot test lives under image/tests, which no image key counts; its own proof counts it.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for rel in ("release/ci-plan.py", ".github/workflows/image.yml", "schema/profile.schema.json",
                        "image/build.sh", "image/tests/boot/boottest.py", "image/tests/boot/pins.json"):
                (root / rel).parent.mkdir(parents=True, exist_ok=True)
                (root / rel).write_bytes((ROOT / rel).read_bytes())
            boot, image = plan_mod.proof_image_boot("e", root), plan_mod.image_preview("a", TAG, root)
            with (root / "image/tests/boot/pins.json").open("a") as f:
                f.write("\n")
            (root / "image/tests/boot/__pycache__").mkdir()
            (root / "image/tests/boot/__pycache__/boottest.cpython-313.pyc").write_bytes(b"cache")
            self.assertNotEqual(plan_mod.proof_image_boot("e", root), boot)
            self.assertEqual(plan_mod.image_preview("a", TAG, root), image)
            pins = plan_mod.proof_image_boot("e", root)
            (root / "image/tests/boot/__pycache__/boottest.cpython-313.pyc").write_bytes(b"other")
            self.assertEqual(plan_mod.proof_image_boot("e", root), pins)

    def test_a_workflow_or_the_plan_changes_its_proof(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for rel in ("release/ci-plan.py", "release/tools.Dockerfile", "packages/install-check.sh",
                        ".github/workflows/platform.yml"):
                (root / rel).parent.mkdir(parents=True, exist_ok=True)
                (root / rel).write_bytes((ROOT / rel).read_bytes())
            before = plan_mod.proof_platform_install("e", root)
            with (root / ".github/workflows/platform.yml").open("a") as f:
                f.write("# a new step\n")
            after_workflow = plan_mod.proof_platform_install("e", root)
            with (root / "release/ci-plan.py").open("a") as f:
                f.write("# changed\n")
            self.assertEqual(len({before, after_workflow, plan_mod.proof_platform_install("e", root)}), 3)

    def test_set_prefix_ignores_order(self) -> None:
        self.assertEqual(plan_mod.set_prefix(["b", "a"]), plan_mod.set_prefix(["a", "b"]))


class PlanTest(unittest.TestCase):
    def setUp(self) -> None:
        self.modules = plan_mod.module_keys()
        self.set_prefix = plan_mod.set_prefix(self.modules)

    def run_plan(self, entries, flavor="preview", **kwargs):
        return plan_mod.plan(lookup(FakeAPI(entries)), flavor, TAG, ID, DEBIAN, **kwargs)

    def test_cold(self) -> None:
        out = self.run_plan([])
        self.assertEqual((out["agent"], out["platform"], out["platform_install"]), ("run", "run", "run"))
        self.assertEqual((out["collect"], out["install_test"], out["repo"], out["repo_checks"], out["image"]),
                         ("run", "run", "run", "run", "run"))
        self.assertEqual(len(json.loads(out["misses"])), len(self.modules))
        self.assertEqual((out["image_trust"], out["image_boot"]), ("run", "run"))

    def warm_entries(self):
        agent = f"{plan_mod.agent_prefix(TAG, ID)}-1-1"
        platform = f"{plan_mod.platform_prefix(TAG, ID)}-1-1"
        set_key = f"{self.set_prefix}-1-1"
        return [
            (agent, MAIN), (platform, MAIN), (set_key, MAIN),
            (f"{plan_mod.proof_platform_install(platform)}-1-1", MAIN),
            (f"{plan_mod.proof_emulators_install(set_key)}-1-1", MAIN),
            (f"{plan_mod.proof_repo(agent, platform, set_key, DEBIAN)}-1-1", MAIN),
            (f"{plan_mod.image_preview(agent, TAG)}-1-1", MAIN),
            (f"{plan_mod.proof_image_boot(plan_mod.image_preview(agent, TAG) + '-1-1')}-1-1", MAIN),
            (f"{plan_mod.tools_prefix()}-1-1", MAIN),
        ]

    def test_an_unchanged_preview_is_proven(self) -> None:
        out = self.run_plan(self.warm_entries())
        for stage in ("agent", "platform", "platform_install", "build", "collect", "install_test", "repo_checks", "image",
                      "image_boot"):
            self.assertEqual(out[stage], "hit", stage)
        self.assertEqual(out["repo"], "run")  # a preview signs with its own run's key
        self.assertEqual(out["misses"], "[]")
        self.assertTrue(out["tools_key"].startswith("tools-v1-"))
        self.assertIn("proven by cache key", out["summary"])

    def test_force_re_earns_every_proof_and_keeps_the_entries(self) -> None:
        out = self.run_plan(self.warm_entries(), force=True)
        self.assertEqual((out["agent"], out["collect"]), ("hit", "hit"))
        for stage in ("platform", "platform_install", "install_test", "repo_checks", "image", "image_boot"):
            self.assertEqual(out[stage], "run", stage)

    def test_a_new_image_is_booted_and_another_images_proof_is_no_proof(self) -> None:
        entries = [e for e in self.warm_entries() if not e[0].startswith("image-preview-")]
        out = self.run_plan(entries)
        self.assertEqual(out["image_boot"], "run")
        self.assertIn("image boot test: image built in this run", json.loads(out["summary"]))
        newer = f"{plan_mod.image_preview(entries[0][0], TAG)}-2-1"
        out = self.run_plan(entries + [(newer, MAIN)])
        self.assertEqual((out["image"], out["image_key"], out["image_boot"]), ("hit", newer, "run"))

    def test_a_release_reads_no_proof_and_builds_its_own_packages(self) -> None:
        out = plan_mod.plan(lookup(FakeAPI(self.warm_entries()), [MAIN]), "release", "v1.0.0", ID, "1.0.0")
        for stage in ("agent", "platform", "platform_install", "install_test", "repo_checks", "image", "image_boot"):
            self.assertEqual(out[stage], "run", stage)
        self.assertEqual((out["agent_prefix"], out["agent_key"], out["image_trust"]), ("", "", "skip"))
        # Content-addressed emulator outputs are still reused.
        self.assertEqual(out["collect"], "hit")

    def test_a_proof_of_other_entries_is_no_proof(self) -> None:
        entries = self.warm_entries()
        entries[1] = (f"{plan_mod.platform_prefix(TAG, ID)}-2-1", MAIN)  # newer platform entry, no proof for it
        out = self.run_plan(entries + [(f"{plan_mod.platform_prefix(TAG, ID)}-2-1", MAIN)])
        self.assertEqual((out["platform"], out["platform_install"], out["repo_checks"]), ("run", "run", "run"))

    def test_misses_are_the_modules_the_indexed_set_lacks(self) -> None:
        old = "emulators-set-v1-0000000000000000-1-1"
        present = self.modules[1:]
        out = self.run_plan([(f"{self.modules[0]}-3-1", MAIN)], index_modules=present, old_set=old)
        misses = json.loads(out["misses"])
        self.assertEqual([m["cache_key"] for m in misses], [self.modules[0]])
        self.assertEqual(misses[0]["entry"], f"{self.modules[0]}-3-1")
        self.assertEqual(out["old_set_key"], old)
        self.assertEqual((out["build"], out["collect"], out["install_test"]), ("run", "run", "run"))

    def test_output_lines_refuse_newlines(self) -> None:
        with self.assertRaises(plan_mod.PlanError):
            plan_mod.output_lines({"a": "x\ny"})


class FetchReleasedTest(unittest.TestCase):
    RELEASE_TEXT = "Origin: arcade\nSHA256:\n abc 10 Packages\n def 5 Packages.gz\n"
    PACKAGES = (
        "Package: arcade-lr-fceumm\nVersion: 1.2.3+arcade1\nArchitecture: arm64\nFilename: arcade-lr-fceumm_1.2.3.arcade1_arm64.deb\n"
        "SHA256: 00\n\nPackage: arcade-lr-fceumm\nVersion: 1.2.3+arcade2\nArchitecture: arm64\nFilename: x.deb\nSHA256: 11\n"
    )

    def test_release_tags_are_published_releases_newest_first(self) -> None:
        listing = [
            {"tag_name": "v0.1.0", "published_at": "2026-12-01"},
            {"tag_name": "v0.1.0-pr.1.6", "published_at": "2026-12-05"},
            {"tag_name": "v0.2.0", "published_at": "2026-12-09"},
            {"tag_name": "v0.3.0", "draft": True, "published_at": None},
        ]
        self.assertEqual(fetch_mod.release_tags(listing), ["v0.2.0", "v0.1.0"])

    def test_signed_hash_and_package(self) -> None:
        self.assertEqual(fetch_mod.signed_sha256(self.RELEASE_TEXT, "Packages"), "abc")
        with self.assertRaises(fetch_mod.VerifyError):
            fetch_mod.signed_sha256(self.RELEASE_TEXT, "Sources")
        found = fetch_mod.find_package(self.PACKAGES, "arcade-lr-fceumm", "1.2.3+arcade2")
        self.assertEqual(found["SHA256"], "11")
        self.assertIsNone(fetch_mod.find_package(self.PACKAGES, "arcade-lr-fceumm", "1.2.3+arcade3"))

    def fake_releases(self, packages_by_tag: dict[str, str], debs: dict[str, bytes] | None = None):
        """A getter serving a listing, each release's InRelease and Packages, and .debs by file name."""
        listing = [{"tag_name": tag, "published_at": f"2026-12-{i + 1:02d}"} for i, tag in enumerate(packages_by_tag)]
        def getter(url: str, token: str) -> bytes:
            if url.startswith("https://api.github.com/"):
                return json.dumps(listing).encode()
            tag, name = url.split("/download/")[1].split("/")
            if name == "InRelease":
                sha = hashlib.sha256(packages_by_tag[tag].encode()).hexdigest()
                return f"SHA256:\n {sha} 1 Packages\n".encode()
            if name == "Packages":
                return packages_by_tag[tag].encode()
            return (debs or {})[name]
        return getter

    def setUp(self) -> None:
        # The signature check is test_only_the_stable_key_verifies's; here InRelease is taken as signed.
        original = self.real_verified_release = fetch_mod.verified_release
        fetch_mod.verified_release = lambda inrelease, key: inrelease.decode()
        self.addCleanup(setattr, fetch_mod, "verified_release", original)

    @staticmethod
    def stanza(package: str, version: str, data: bytes, filename: str = "p.deb") -> str:
        return (f"Package: {package}\nVersion: {version}\nArchitecture: arm64\nFilename: {filename}\n"
                f"SHA256: {hashlib.sha256(data).hexdigest()}\n")

    def test_fetch_takes_the_newest_release_that_lists_the_version(self) -> None:
        getter = self.fake_releases({"v0.1.0": self.stanza("arcade-x", "1+arcade1", b"old", "old.deb"),
                                     "v0.2.0": self.stanza("arcade-x", "1+arcade2", b"new", "new.deb")},
                                    {"old.deb": b"old", "new.deb": b"new"})
        with tempfile.TemporaryDirectory() as out:
            path, tag = fetch_mod.fetch("o/r", "arcade-x", "1+arcade1", Path(out), getter=getter)
            self.assertEqual((path.read_bytes(), tag), (b"old", "v0.1.0"))
            self.assertIsNone(fetch_mod.fetch("o/r", "arcade-x", "1+arcade3", Path(out), getter=getter))

    def test_fetch_refuses_bytes_that_differ_from_packages(self) -> None:
        getter = self.fake_releases({"v0.1.0": self.stanza("arcade-x", "1+arcade1", b"signed")}, {"p.deb": b"other"})
        with tempfile.TemporaryDirectory() as out, self.assertRaises(fetch_mod.VerifyError):
            fetch_mod.fetch("o/r", "arcade-x", "1+arcade1", Path(out), getter=getter)

    def test_check_names_a_released_version_with_other_bytes(self) -> None:
        getter = self.fake_releases({"v0.1.0": self.stanza("arcade-x", "1+arcade1", b"released")})
        released = fetch_mod.released_hashes("o/r", getter=getter)
        same = hashlib.sha256(b"released").hexdigest()
        lines = fetch_mod.check([("arcade-x", "1+arcade1", same), ("arcade-x", "1+arcade2", "ff"),
                                 ("arcade-y", "1+arcade1", "ee")], released)
        self.assertEqual(lines, ["arcade-x 1+arcade1: the bytes of v0.1.0", "arcade-x 1+arcade2: in no release",
                                 "arcade-y 1+arcade1: in no release"])
        lines = fetch_mod.check([("arcade-x", "1+arcade1", "ff")], released)
        self.assertTrue(lines[0].startswith("DIFFERS arcade-x 1+arcade1"))

    def test_two_releases_that_disagree_fail(self) -> None:
        getter = self.fake_releases({"v0.1.0": self.stanza("arcade-x", "1+arcade1", b"a"),
                                     "v0.2.0": self.stanza("arcade-x", "1+arcade1", b"b")})
        with self.assertRaises(fetch_mod.VerifyError):
            fetch_mod.released_hashes("o/r", getter=getter)

    def test_transport_failures_are_retried_and_never_a_miss(self) -> None:
        calls: list[str] = []
        def flaky(request, timeout):
            calls.append(request.full_url)
            if len(calls) < 3:
                raise urllib.error.HTTPError(request.full_url, 502, "Bad Gateway", {}, None)
            return io.BytesIO(b"body")
        original = urllib.request.urlopen
        urllib.request.urlopen = flaky
        self.addCleanup(setattr, urllib.request, "urlopen", original)
        self.assertEqual(fetch_mod.get("https://example.invalid/x", sleep=lambda s: None), b"body")
        calls.clear()
        urllib.request.urlopen = lambda request, timeout: (_ for _ in ()).throw(urllib.error.URLError("reset"))
        with self.assertRaises(fetch_mod.TransportError):
            fetch_mod.get("https://example.invalid/x", sleep=lambda s: None)
        # A published release missing an index file is a release that does not verify.
        urllib.request.urlopen = lambda request, timeout: (_ for _ in ()).throw(
            urllib.error.HTTPError(request.full_url, 404, "Not Found", {}, None))
        with self.assertRaises(fetch_mod.VerifyError):
            fetch_mod.get("https://example.invalid/x", sleep=lambda s: None)

    def test_only_the_stable_key_verifies(self) -> None:
        # A clear-signed file made with any other key fails verification against the committed key.
        with tempfile.TemporaryDirectory() as home:
            env = {"GNUPGHOME": home, "PATH": "/usr/bin:/bin"}
            subprocess.run(["gpg", "--batch", "--quiet", "--passphrase", "", "--quick-gen-key", "other", "ed25519", "sign", "never"],
                           check=True, env=env)
            signed = subprocess.run(["gpg", "--batch", "--clearsign"], input=self.RELEASE_TEXT.encode(), check=True,
                                    capture_output=True, env=env).stdout
            subprocess.run(["gpgconf", "--kill", "all"], env=env, check=False)
        with self.assertRaises(fetch_mod.VerifyError):
            self.real_verified_release(signed, fetch_mod.STABLE_KEY)


if __name__ == "__main__":
    sys.exit(unittest.main())
