#!/usr/bin/env python3
"""Release versions: a release tag, the Debian version arcade's own packages carry, and the build id.

The mapping is docs/profile.md#release-tags-and-package-versions:

    v1.4.0                  -> 1.4.0
    v0.1.0-pr.c0123456789ab -> 0.1.0~prc0123456789ab   (a preview: sorts below 0.1.0)
    v0.1.0-pr.12.34         -> 0.1.0~pr12.34            (the older preview form, still accepted)

A preview's tag carries the build id: a hash of everything arcade's own packages are built from
(docs/release.md#versions), so the same inputs always get the same version and the same bytes.

Subcommands print `key=value` lines for $GITHUB_OUTPUT:

    version.py plan [--next-version X.Y.Z --epoch N]
                                    flavor, tag, plain, debian, id, epoch and the preview_* values:
                                    a release when semantic-release computed X.Y.Z, else a preview
    version.py preview              the preview of the checkout's build id
    version.py tag <tag>            tag, plain and debian of any release tag
    version.py id                   the build id and what it hashes (for a reader)

Standard library only, so it runs on any runner's python3; `plan`, `preview` and `id` need git.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# The base of every preview until the first release; docs/release.md#versions says why it is fixed.
PREVIEW_BASE = "0.1.0"
# SOURCE_DATE_EPOCH of every preview build (2026-01-01T00:00:00Z): a constant, so a preview's bytes
# depend on its inputs alone (docs/release.md#reproducible-bytes). A release uses its commit's time.
PREVIEW_EPOCH = 1767225600

SEMVER = r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)"
NUMBER = r"[1-9][0-9]*"
ID_LENGTH = 12
# The profile schema's `release` pattern (schema/profile.schema.json); a test keeps the two equal.
TAG = re.compile(
    rf"^v(?P<core>{SEMVER})(-pr\.((?P<pr>{NUMBER})\.(?P<run>{NUMBER})|c(?P<id>[0-9a-f]{{{ID_LENGTH}}})))?$"
)

# What the build id hashes besides the trees below (docs/release.md#versions). The toolchain and the
# workflows that build the packages are inputs: their build steps (flags, environment) change the bytes.
ID_TREES = ("agent", "packages")
ID_FILES = (
    "schema/profile.schema.json",
    "release/version.py",
    "release/tools.Dockerfile",
    ".github/workflows/agent.yml",
    ".github/workflows/platform.yml",
)
# Build output that a working tree may hold; never tracked, excluded all the same.
NOT_INPUT_DIRS = re.compile(r"(^|/)dist(/|$)")


class VersionError(ValueError):
    pass


@dataclass(frozen=True)
class Version:
    tag: str  # v0.1.0-pr.c0123456789ab
    plain: str  # the tag without its v: file names such as arcade-base-<plain>.img.xz
    debian: str  # 0.1.0~prc0123456789ab

    def lines(self, prefix: str = "") -> str:
        return f"{prefix}tag={self.tag}\n{prefix}plain={self.plain}\n{prefix}debian={self.debian}\n"


def from_tag(tag: str) -> Version:
    if not TAG.fullmatch(tag):
        raise VersionError(f"{tag!r} is not a release tag (vX.Y.Z, vX.Y.Z-pr.c<build id> or vX.Y.Z-pr.<PR>.<run>)")
    plain = tag[1:]
    # `-pr.` becomes `~pr`: a preview sorts below the release it previews.
    return Version(tag=tag, plain=plain, debian=plain.replace("-pr.", "~pr", 1))


def preview(build_id: str, base: str = PREVIEW_BASE) -> Version:
    if not re.fullmatch(rf"[0-9a-f]{{{ID_LENGTH}}}", build_id):
        raise VersionError(f"{build_id!r} is not a build id ({ID_LENGTH} lowercase hex digits)")
    return from_tag(f"v{base}-pr.c{build_id}")


def release(version: str) -> Version:
    if not re.fullmatch(SEMVER, version):
        raise VersionError(f"{version!r} is not X.Y.Z (semantic-release's next version)")
    return from_tag(f"v{version}")


# The build id ---------------------------------------------------------------------------------------


def _not_inputs() -> re.Pattern[str]:
    """The emulators part's rule for files that change no package (tests, caches): one rule for both."""
    spec = importlib.util.spec_from_file_location("arcade_emulator_pins", ROOT / "emulators" / "tools" / "pins.py")
    assert spec and spec.loader
    pins = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(pins)
    return pins.NOT_INPUTS


NOT_INPUTS = _not_inputs()


def is_input(path: str) -> bool:
    return not (NOT_INPUTS.search(path) or NOT_INPUT_DIRS.search(path))


def tracked_blobs(root: Path, paths: tuple[str, ...]) -> dict[str, str]:
    """Path to git blob id of every tracked file under `paths` (the index, as `git ls-files -s`)."""
    out = subprocess.run(
        ["git", "-C", str(root), "ls-files", "-s", "-z", "--", *paths], check=True, capture_output=True, text=True
    ).stdout
    blobs = {}
    for record in filter(None, out.split("\0")):
        meta, path = record.split("\t", 1)
        blobs[path] = meta.split()[1]
    return blobs


def id_material(root: Path = ROOT) -> dict:
    trees = {p: b for p, b in tracked_blobs(root, ID_TREES).items() if is_input(p)}
    files = tracked_blobs(root, ID_FILES)
    missing = sorted(set(ID_FILES) - set(files))
    if missing:
        raise VersionError(f"the build id's inputs are not tracked: {', '.join(missing)}")
    depends = subprocess.run(
        [sys.executable, "-I", str(root / "packages" / "emulator-depends.py")], check=True, capture_output=True, text=True
    ).stdout
    return {"trees": trees, "files": files, "emulator-depends": depends}


def build_id(root: Path = ROOT) -> str:
    canonical = json.dumps(id_material(root), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()[:ID_LENGTH]


# Command line --------------------------------------------------------------------------------------


def plan_lines(next_version: str, epoch: int | None, root: Path = ROOT) -> str:
    """Every value the pipeline's plan job publishes (docs/release.md#versions)."""
    ident = build_id(root)
    preview_version = preview(ident)
    if next_version:
        if epoch is None:
            raise VersionError("a release needs --epoch (its commit's committer time)")
        flavor, version, epoch_out = "release", release(next_version), epoch
    else:
        flavor, version, epoch_out = "preview", preview_version, PREVIEW_EPOCH
    return (
        f"flavor={flavor}\n{version.lines()}id={ident}\nepoch={epoch_out}\n"
        f"{preview_version.lines('preview_')}preview_epoch={PREVIEW_EPOCH}\n"
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("plan", help="the pipeline's version outputs")
    p.add_argument("--next-version", default="", help="semantic-release's X.Y.Z; empty for a preview")
    p.add_argument("--epoch", type=int, help="a release's SOURCE_DATE_EPOCH")
    sub.add_parser("preview", help="the preview of the checkout's build id")
    t = sub.add_parser("tag", help="any release tag")
    t.add_argument("tag")
    sub.add_parser("id", help="the build id, and what it hashes")
    args = parser.parse_args(argv)
    try:
        if args.command == "plan":
            sys.stdout.write(plan_lines(args.next_version, args.epoch))
        elif args.command == "preview":
            sys.stdout.write(preview(build_id()).lines())
        elif args.command == "tag":
            sys.stdout.write(from_tag(args.tag).lines())
        else:
            print(json.dumps(id_material(), indent=1, sort_keys=True))
            print(f"id={build_id()}")
    except (VersionError, subprocess.CalledProcessError) as error:
        print(f"version.py: {error}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
