#!/usr/bin/env python3
"""Release versions: a release tag and the Debian version arcade's own packages carry.

The mapping is docs/profile.md#release-tags-and-package-versions:

    v1.4.0           -> 1.4.0
    v0.1.0-pr.12.34  -> 0.1.0~pr12.34   (sorts below 0.1.0, so a preview never outranks a release)

Subcommands print `key=value` lines for $GITHUB_OUTPUT (tag, plain, debian):

    version.py preview --pr 12 --run 34     a pull request's preview (docs/release.md#versions)
    version.py release 1.4.0                the version semantic-release computed for main
    version.py tag v0.1.0-pr.12.34          any release tag

Standard library only, so it runs on any runner's python3.
"""

from __future__ import annotations

import argparse
import re
import sys
from dataclasses import dataclass

# The base of every preview until the first release; docs/release.md#versions says why it is fixed.
PREVIEW_BASE = "0.1.0"

SEMVER = r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)"
NUMBER = r"[1-9][0-9]*"
# The profile schema's `release` pattern (schema/profile.schema.json); a test keeps the two equal.
TAG = re.compile(rf"^v(?P<core>{SEMVER})(-pr\.(?P<pr>{NUMBER})\.(?P<run>{NUMBER}))?$")


class VersionError(ValueError):
    pass


@dataclass(frozen=True)
class Version:
    tag: str  # v0.1.0-pr.12.34
    plain: str  # 0.1.0-pr.12.34 (the tag without its v: file names such as arcade-base-<plain>.img.xz)
    debian: str  # 0.1.0~pr12.34

    def lines(self) -> str:
        return f"tag={self.tag}\nplain={self.plain}\ndebian={self.debian}\n"


def from_tag(tag: str) -> Version:
    match = TAG.fullmatch(tag)
    if not match:
        raise VersionError(f"{tag!r} is not a release tag (vX.Y.Z or vX.Y.Z-pr.<PR>.<run>)")
    core, pr, run = match["core"], match["pr"], match["run"]
    debian = f"{core}~pr{pr}.{run}" if pr else core
    return Version(tag=tag, plain=tag[1:], debian=debian)


def preview(pr: int, run: int, base: str = PREVIEW_BASE) -> Version:
    if pr < 1 or run < 1:
        raise VersionError(f"pull request and run numbers start at 1 (got {pr}, {run})")
    return from_tag(f"v{base}-pr.{pr}.{run}")


def release(version: str) -> Version:
    if not re.fullmatch(SEMVER, version):
        raise VersionError(f"{version!r} is not X.Y.Z (semantic-release's next version)")
    return from_tag(f"v{version}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("preview", help="a pull request's preview version")
    p.add_argument("--pr", type=int, required=True)
    p.add_argument("--run", type=int, required=True)
    p.add_argument("--base", default=PREVIEW_BASE)
    r = sub.add_parser("release", help="a release from semantic-release's X.Y.Z")
    r.add_argument("version")
    t = sub.add_parser("tag", help="any release tag")
    t.add_argument("tag")
    args = parser.parse_args(argv)
    try:
        if args.command == "preview":
            version = preview(args.pr, args.run, args.base)
        elif args.command == "release":
            version = release(args.version)
        else:
            version = from_tag(args.tag)
    except VersionError as error:
        print(f"version.py: {error}", file=sys.stderr)
        return 2
    sys.stdout.write(version.lines())
    return 0


if __name__ == "__main__":
    sys.exit(main())
