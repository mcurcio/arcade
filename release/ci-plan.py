#!/usr/bin/env python3
"""The pipeline's plan: every cache key, and which stages a run must do (docs/release.md#caches-and-proofs).

This file is the one home of the key formulas and the only code that looks entries up. Every saved
entry is immutable and carries `-<run id>-<attempt>` after its key; a lookup asks GitHub's REST API
for the newest entry under `<key>-` in the scopes this run may read, and a consumer restores that
exact entry key. A proof is an entry that says a check passed on exactly the entries its key names.

    ci-plan.py plan [--force] [--index-modules FILE]   the plan, as $GITHUB_OUTPUT lines
    ci-plan.py index                                   the newest set index whose set still exists
    ci-plan.py key <name> [--entry K]...               one key prefix, for the job that saves it
    ci-plan.py lookup <prefix> [--exact]               the newest entry under a prefix (or that key)
    ci-plan.py missing-modules <set dir>               the matrix modules a collected set lacks

The plan reads the version job's values from the environment (FLAVOR, TAG, DEBIAN, ID, PREVIEW_TAG,
PREVIEW_DEBIAN) and the run's from GitHub's (GITHUB_REPOSITORY, GITHUB_EVENT_NAME, GITHUB_REF,
PR, GH_TOKEN). Standard library only.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import re
import sys
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterable
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ARCH = "arm64"  # every job that saves an entry runs on ubuntu-24.04-arm
MAIN = "refs/heads/main"
IMAGE_RUNNER = "ubuntu-24.04-arm"
PREVIEW_XZ = "-T0 -1"
# The boot test is test code: its key counts it by itself, caches aside (docs/image.md#the-boot-test).
BOOT_TEST = "image/tests/boot"
CACHES = re.compile(r"(^|/)__pycache__(/|$)|\.pyc$")


def _pins():
    spec = importlib.util.spec_from_file_location("arcade_emulator_pins", ROOT / "emulators" / "tools" / "pins.py")
    assert spec and spec.loader
    pins = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(pins)
    return pins


PINS = _pins()


class PlanError(Exception):
    pass


# Hashes --------------------------------------------------------------------------------------------


def h(value: object) -> str:
    """The first 16 hex digits of the SHA-256 of `value` as canonical JSON (sorted keys)."""
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()[:16]


def digest(*paths: str, root: Path = ROOT, skip: re.Pattern[str] | None = None) -> dict[str, str]:
    """Path to SHA-256 of every file under `paths` (files or folders), tests and caches excluded (or
    what `skip` matches instead)."""
    skip = skip or PINS.NOT_INPUTS
    out = {}
    for rel in paths:
        base = root / rel
        files = [base] if base.is_file() else sorted(p for p in base.rglob("*") if p.is_file())
        if not files:
            raise PlanError(f"{rel} holds no file")
        for path in files:
            name = path.relative_to(root).as_posix()
            if not skip.search(name):
                out[name] = hashlib.sha256(path.read_bytes()).hexdigest()
    return out


def trixie(root: Path = ROOT) -> str:
    """The bare Debian trixie the install checks run in: release/tools.Dockerfile's ARG TRIXIE."""
    match = re.search(r"^ARG TRIXIE=(\S+)$", (root / "release" / "tools.Dockerfile").read_text(), re.MULTILINE)
    if not match:
        raise PlanError("release/tools.Dockerfile has no ARG TRIXIE line")
    return match.group(1)


def workflow(name: str, root: Path = ROOT) -> dict[str, str]:
    return digest(f".github/workflows/{name}.yml", root=root)


# Keys ----------------------------------------------------------------------------------------------
# One function per entry family; docs/release.md#caches-and-proofs lists them.


def tools_prefix(root: Path = ROOT) -> str:
    # The same formula as .github/actions/tools-container: the Dockerfile's bytes.
    data = (root / "release" / "tools.Dockerfile").read_bytes()
    return f"tools-v1-{ARCH}-{hashlib.sha256(data).hexdigest()[:16]}"


def agent_prefix(tag: str, ident: str) -> str:
    return f"debs-agent-v1-{tag}-{ident}"


def platform_prefix(tag: str, ident: str) -> str:
    return f"debs-platform-v1-{tag}-{ident}"


def module_keys(root: Path = ROOT) -> list[str]:
    return [m["cache_key"] for m in PINS.matrix(PINS.load(root / "emulators" / "modules.json"))]


def set_prefix(keys: Iterable[str]) -> str:
    return f"emulators-set-v1-{h(sorted(keys))}"


INDEX_PREFIX = "emulators-set-index-v1-"


def index_prefix(set_entry: str) -> str:
    return f"{INDEX_PREFIX}{set_entry}"


def plan_hash(root: Path = ROOT) -> dict[str, str]:
    return digest("release/ci-plan.py", root=root)


def proof_platform_install(platform_entry: str, root: Path = ROOT) -> str:
    material = [platform_entry, digest("packages/install-check.sh", root=root), trixie(root),
                workflow("platform", root), plan_hash(root)]
    return f"proof-v1-platform-install-{h(material)}"


def proof_emulators_install(set_entry: str, root: Path = ROOT) -> str:
    material = [set_entry, digest("emulators/build", "emulators/tools", "emulators/modules.json", root=root),
                trixie(root), workflow("emulators", root), plan_hash(root)]
    return f"proof-v1-emulators-install-{h(material)}"


def proof_repo(agent_entry: str, platform_entry: str, set_entry: str, debian: str, root: Path = ROOT) -> str:
    scripts = {k: v for k, v in digest("release", root=root).items() if re.fullmatch(r"release/[^/]+\.sh", k)}
    material = [agent_entry, platform_entry, set_entry, scripts,
                digest("examples/profile.example.json", "emulators/build/raspberrypi-archive-keyring.asc", root=root),
                trixie(root), debian, workflow("repo", root), plan_hash(root)]
    return f"proof-v1-repo-{h(material)}"


def image_preview(agent_entry: str, tag: str, root: Path = ROOT) -> str:
    material = [agent_entry, tag, digest("image", "schema/profile.schema.json", root=root), IMAGE_RUNNER,
                PREVIEW_XZ, workflow("image", root), plan_hash(root)]
    return f"image-preview-v1-{h(material)}"


def proof_image_boot(image_entry: str, root: Path = ROOT) -> str:
    material = [image_entry, digest(BOOT_TEST, root=root, skip=CACHES), IMAGE_RUNNER, workflow("image", root),
                plan_hash(root)]
    return f"proof-v1-image-boot-{h(material)}"


# Lookups -------------------------------------------------------------------------------------------


def scopes(event: str, ref: str, pr: str) -> list[str]:
    """The refs whose entries this run may consume (GitHub's own cache scoping, checked again here):
    a pull request its merge ref and main; anything on main, main only; another branch, itself and main."""
    if event == "pull_request":
        if not pr.isdigit():
            raise PlanError(f"a pull request needs its number (PR={pr!r})")
        return [f"refs/pull/{pr}/merge", MAIN]
    return [MAIN] if ref == MAIN else [ref, MAIN]


Fetch = Callable[[str], dict]


def github_fetch(token: str) -> Fetch:
    def fetch(path: str) -> dict:
        request = urllib.request.Request(
            f"https://api.github.com{path}",
            headers={"Accept": "application/vnd.github+json", "Authorization": f"Bearer {token}",
                     "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "arcade-ci-plan"},
        )
        with urllib.request.urlopen(request, timeout=30) as response:
            return json.load(response)

    return fetch


class Lookup:
    """The newest entry under a prefix, in the first scope that has one (docs/release.md#caches-and-proofs)."""

    def __init__(self, repo: str, refs: list[str], fetch: Fetch):
        self.repo, self.refs, self.fetch = repo, refs, fetch

    def entries(self, prefix: str) -> list[dict]:
        found = []
        for ref in self.refs:
            query = urllib.parse.urlencode(
                {"key": prefix, "ref": ref, "sort": "created_at", "direction": "desc", "per_page": 100}
            )
            items = self.fetch(f"/repos/{self.repo}/actions/caches?{query}").get("actions_caches", [])
            # The API's ref filter is asked for and checked: an entry of another scope is never taken,
            # so no pull request can plant an entry that main's plan would choose and fail to restore.
            mine = [i for i in items if i.get("ref") == ref and str(i.get("key", "")).startswith(prefix)]
            mine.sort(key=lambda i: i.get("created_at", ""), reverse=True)
            found.extend(mine)
            if mine:
                break
        return found

    def newest(self, prefix: str) -> str:
        """The newest saved entry `<prefix>-<run>-<attempt>`, or ''. The bare key also counts: emulator
        modules saved before saves carried a run suffix (docs/emulators.md#how-a-module-is-built)."""
        pattern = re.compile(rf"^{re.escape(prefix)}(-[0-9]+-[0-9]+)?$")
        for item in self.entries(prefix):
            if pattern.match(item["key"]):
                return item["key"]
        return ""

    def exists(self, key: str) -> bool:
        return any(item["key"] == key for item in self.entries(key))


# The plan ------------------------------------------------------------------------------------------


def plan(
    lookup: Lookup, flavor: str, tag: str, ident: str, debian: str, *, force: bool = False,
    index_modules: list[str] | None = None, old_set: str = "", root: Path = ROOT,
) -> dict[str, str]:
    """The stages of one flavor. A release reads no proof and builds its own packages; a preview reuses
    what an entry or a proof covers, and `force` (the schedule) re-earns every proof."""
    if flavor not in ("preview", "release"):
        raise PlanError(f"unknown flavor {flavor!r}")
    preview = flavor == "preview"
    proofs = preview and not force
    out: dict[str, str] = {"flavor": flavor, "tools_key": lookup.newest(tools_prefix(root))}
    reasons: list[str] = []

    def proven(name: str, prefix: str) -> str:
        key = lookup.newest(prefix) if proofs else ""
        reasons.append(f"{name}: proven by cache key `{key}`" if key else f"{name}: no proof under `{prefix}`")
        return key

    # Own packages: entries only for previews (a release always builds them, so a version never names a
    # build made at another epoch).
    out["agent_prefix"] = agent_prefix(tag, ident) if preview else ""
    out["agent_key"] = lookup.newest(out["agent_prefix"]) if preview else ""
    out["agent"] = "hit" if out["agent_key"] else "run"
    out["platform_prefix"] = platform_prefix(tag, ident) if preview else ""
    out["platform_key"] = lookup.newest(out["platform_prefix"]) if preview else ""
    install = proven("platform install", proof_platform_install(out["platform_key"], root)) if out["platform_key"] else ""
    out["platform_install"] = "hit" if install else "run"
    out["platform"] = "hit" if out["platform_key"] and install else "run"

    # Emulators: the exact set, else the newest indexed set plus the modules it lacks.
    keys = module_keys(root)
    out["set_prefix"] = set_prefix(keys)
    out["set_key"] = lookup.newest(out["set_prefix"])
    matrix = PINS.matrix(PINS.load(root / "emulators" / "modules.json"))
    if out["set_key"]:
        misses, out["old_set_key"] = [], ""
    else:
        present = set(index_modules or []) if old_set else set()
        misses = [dict(m, entry=lookup.newest(m["cache_key"])) for m in matrix if m["cache_key"] not in present]
        out["old_set_key"] = old_set
    out["misses"] = json.dumps(misses, separators=(",", ":"))
    out["build"] = "run" if misses else "hit"
    out["collect"] = "hit" if out["set_key"] else "run"
    emu = proven("emulator install test", proof_emulators_install(out["set_key"], root)) if out["set_key"] else ""
    out["install_test"] = "hit" if emu else "run"

    # The repository job always runs, since a preview signs with its own run's key; a proof skips only
    # its apt and install checks.
    out["repo"] = "run"
    repo_proof = ""
    if out["agent_key"] and out["platform_key"] and out["set_key"]:
        repo_proof = proven("repository checks", proof_repo(out["agent_key"], out["platform_key"], out["set_key"], debian, root))
    out["repo_checks"] = "hit" if repo_proof else "run"

    # The image: a preview's base image is cached by its agent entry; a release always builds.
    image = lookup.newest(image_preview(out["agent_key"], tag, root)) if preview and out["agent_key"] and not force else ""
    out["image_key"] = image
    out["image"] = "hit" if image else "run"
    out["image_trust"] = "run" if preview else "skip"
    reasons.append(f"image: from cache key `{image}`" if image else "image: built")
    # The boot test of that image: a proof skips it only for the exact image entry it booted; an image
    # built in this run has no proof yet (docs/image.md#the-boot-test).
    if image:
        boot = proven("image boot test", proof_image_boot(image, root))
    else:
        boot = ""
        reasons.append("image boot test: image built in this run")
    out["image_boot"] = "hit" if boot else "run"
    out["summary"] = json.dumps(reasons)
    return out


def output_lines(values: dict[str, str]) -> str:
    lines = []
    for key, value in values.items():
        if "\n" in value:
            raise PlanError(f"{key} holds a newline")
        lines.append(f"{key}={value}\n")
    return "".join(lines)


def summary(values: dict[str, str], prefix: str = "") -> str:
    rows = [f"| {prefix}{stage} | {values[stage]} |" for stage in
            ("agent", "platform", "platform_install", "build", "collect", "install_test", "repo", "repo_checks", "image",
             "image_boot")]
    reasons = "\n".join(f"- {r}" for r in json.loads(values["summary"]))
    return "| Stage | Plan |\n|---|---|\n" + "\n".join(rows) + "\n\n" + reasons + "\n"


# Command line --------------------------------------------------------------------------------------


def env(name: str, default: str | None = None) -> str:
    value = os.environ.get(name, default)
    if value is None:
        raise PlanError(f"{name} is not set")
    return value


def make_lookup() -> Lookup:
    refs = scopes(env("GITHUB_EVENT_NAME"), env("GITHUB_REF"), env("PR", ""))
    return Lookup(env("GITHUB_REPOSITORY"), refs, github_fetch(env("GH_TOKEN")))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("plan")
    p.add_argument("--force", action="store_true", help="re-earn every proof (the schedule)")
    p.add_argument("--index-modules", type=Path, help="the module list of the set index `index` found")
    p.add_argument("--old-set", default="", help="the set entry that index names")
    sub.add_parser("index")
    p = sub.add_parser("key")
    p.add_argument("name", choices=("tools", "agent", "platform", "set", "index", "proof-platform-install",
                                    "proof-emulators-install", "proof-repo", "image-preview",
                                    "proof-image-boot"))
    p.add_argument("--entry", action="append", default=[], help="an exact entry key the key names, in order")
    p.add_argument("--tag", default="")
    p.add_argument("--id", default="")
    p.add_argument("--debian", default="")
    p = sub.add_parser("lookup")
    p.add_argument("prefix")
    p.add_argument("--exact", action="store_true", help="whether that exact entry key exists")
    p = sub.add_parser("missing-modules")
    p.add_argument("set_dir", type=Path)
    args = parser.parse_args(argv)
    try:
        if args.command == "plan":
            modules = json.loads(args.index_modules.read_text()) if args.index_modules else None
            lookup = make_lookup()
            values = plan(lookup, env("FLAVOR"), env("TAG"), env("ID"), env("DEBIAN"), force=args.force,
                          index_modules=modules, old_set=args.old_set)
            if values["flavor"] == "release":
                # The warm leg: this release's packages as main-scope previews (docs/release.md#the-pipeline).
                warm = plan(lookup, "preview", env("PREVIEW_TAG"), env("ID"), env("PREVIEW_DEBIAN"),
                            index_modules=modules, old_set=args.old_set)
                values.update({f"warm_{k}": v for k, v in warm.items() if k in
                               ("agent_prefix", "agent_key", "platform_prefix", "platform_key", "platform_install",
                                "repo_checks", "image_key", "image", "image_boot")})
            sys.stdout.write(output_lines(values))
            print(summary(values), file=sys.stderr)
        elif args.command == "index":
            lookup = make_lookup()
            for item in lookup.entries(INDEX_PREFIX):
                key = item["key"]
                set_entry = re.sub(r"-[0-9]+-[0-9]+$", "", key[len(INDEX_PREFIX):])
                if lookup.exists(set_entry):
                    print(f"key={key}\nset={set_entry}")
                    break
        elif args.command == "key":
            e = args.entry + [""] * 3
            name = args.name
            if name == "tools":
                print(tools_prefix())
            elif name == "agent":
                print(agent_prefix(args.tag, args.id))
            elif name == "platform":
                print(platform_prefix(args.tag, args.id))
            elif name == "set":
                print(set_prefix(module_keys()))
            elif name == "index":
                print(index_prefix(e[0]))
            elif name == "proof-platform-install":
                print(proof_platform_install(e[0]))
            elif name == "proof-emulators-install":
                print(proof_emulators_install(e[0]))
            elif name == "proof-repo":
                print(proof_repo(e[0], e[1], e[2], args.debian))
            elif name == "proof-image-boot":
                print(proof_image_boot(e[0]))
            else:
                print(image_preview(e[0], args.tag))
        elif args.command == "lookup":
            lookup = make_lookup()
            if args.exact:
                print(args.prefix if lookup.exists(args.prefix) else "")
            else:
                print(lookup.newest(args.prefix))
        else:
            present = {p.name for p in args.set_dir.iterdir() if p.is_dir() and any(p.glob("*.deb"))}
            for m in PINS.matrix(PINS.load()):
                if m["cache_key"] not in present:
                    print(m["module"])
    except (PlanError, OSError, KeyError, ValueError) as error:
        print(f"ci-plan.py: {error}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
