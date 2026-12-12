#!/usr/bin/env python3
"""A release's assets (docs/release.md#release-assets): gathered into one flat directory with the
profile schema and a SHA256SUMS over everything, and checked again at the release's URL.

    release-assets.py gather --out DIR --version X.Y.Z ARTIFACT_DIR...
    release-assets.py verify --base URL --release-json FILE

`gather` copies every file of the artifact directories into --out (two files of one name fail), adds
`profile.schema.json` (schema/profile.schema.json, the file arcade-defaults ships and the agent
bundles), and writes `SHA256SUMS` in sha256sum's format over every other file. `verify` checks that
SHA256SUMS at the release's URL names exactly the release's other assets (from the release's API
JSON), that each downloaded asset has its listed SHA-256, and that the published schema is this
checkout's.

Standard library only.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import BinaryIO, Callable

ROOT = Path(__file__).resolve().parent.parent
SCHEMA = ROOT / "schema" / "profile.schema.json"
BUNDLED_SCHEMA = ROOT / "agent" / "arcade_agent" / "data" / "profile.schema.json"
SCHEMA_ASSET = "profile.schema.json"
SUMS = "SHA256SUMS"
# GitHub keeps an asset's name only within these characters (docs/release.md#asset-names).
SAFE_NAME = re.compile(r"[A-Za-z0-9._-]+")


class AssetError(Exception):
    pass


def sha256(stream: BinaryIO) -> str:
    h = hashlib.sha256()
    for chunk in iter(lambda: stream.read(1 << 20), b""):
        h.update(chunk)
    return h.hexdigest()


def sums_text(directory: Path) -> str:
    """sha256sum's format (`<hex>  <name>`, binary-safe names only), every file but SHA256SUMS, by name."""
    lines = []
    for path in sorted(directory.iterdir(), key=lambda p: p.name):
        if path.name == SUMS:
            continue
        with path.open("rb") as f:
            lines.append(f"{sha256(f)}  {path.name}\n")
    return "".join(lines)


def parse_sums(text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for line in text.splitlines():
        match = re.fullmatch(r"([0-9a-f]{64})  (\S+)", line)
        if not match:
            raise AssetError(f"{SUMS} line is not sha256sum's: {line!r}")
        if match.group(2) in out:
            raise AssetError(f"{SUMS} names {match.group(2)} twice")
        out[match.group(2)] = match.group(1)
    return out


def gather(out: Path, version: str, artifacts: list[Path], schema: Path = SCHEMA,
           bundled: Path = BUNDLED_SCHEMA) -> None:
    out.mkdir(parents=True, exist_ok=False)
    for artifact in artifacts:
        if not artifact.is_dir():
            raise AssetError(f"artifact {artifact} is missing")
        for path in sorted(artifact.iterdir()):
            if not path.is_file():
                raise AssetError(f"{path} is not a file: a release's download URL is flat")
            if path.name in (SUMS, SCHEMA_ASSET) or (out / path.name).exists():
                raise AssetError(f"two sources hold {path.name}")
            if not SAFE_NAME.fullmatch(path.name):
                raise AssetError(f"{path.name} has characters GitHub would rename")
            shutil.copyfile(path, out / path.name)
    for required in (f"arcade-base-{version}.img.xz", "InRelease"):
        if not (out / required).is_file():
            raise AssetError(f"no artifact holds {required}")
    if schema.read_bytes() != bundled.read_bytes():
        raise AssetError(f"{bundled} is not {schema}")
    shutil.copyfile(schema, out / SCHEMA_ASSET)
    (out / SUMS).write_text(sums_text(out))


Opener = Callable[[str], BinaryIO]


def fetch(url: str, opener: Opener, attempts: int = 5) -> BinaryIO:
    for attempt in range(attempts):
        try:
            return opener(url)
        except (urllib.error.URLError, OSError) as error:
            if attempt == attempts - 1:
                raise AssetError(f"{url}: {error}") from error
            time.sleep(2 ** attempt)
    raise AssertionError("unreachable")


def verify(base: str, release: dict, opener: Opener, schema: Path = SCHEMA) -> list[str]:
    """Every way the published release departs from its SHA256SUMS."""
    names = {a["name"] for a in release.get("assets", [])}
    if SUMS not in names:
        return [f"the release has no {SUMS} asset"]
    with fetch(base + SUMS, opener) as f:
        sums = parse_sums(f.read().decode())
    problems = []
    for name in sorted(names - {SUMS} - set(sums)):
        problems.append(f"{name} is an asset that {SUMS} does not list")
    for name in sorted(set(sums) - names):
        problems.append(f"{SUMS} lists {name}, which is not an asset")
    for name in sorted(set(sums) & names):
        with fetch(base + name, opener) as f:
            got = sha256(f)
        if got != sums[name]:
            problems.append(f"{name} has SHA-256 {got}, {SUMS} says {sums[name]}")
    with schema.open("rb") as f:
        if sums.get(SCHEMA_ASSET) != sha256(f):
            problems.append(f"the published {SCHEMA_ASSET} is not this checkout's {schema.relative_to(ROOT)}")
    return problems


def urlopen(url: str) -> BinaryIO:
    return urllib.request.urlopen(url, timeout=60)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("gather")
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--version", required=True, help="the release's plain version, X.Y.Z")
    p.add_argument("artifacts", type=Path, nargs="+")
    p = sub.add_parser("verify")
    p.add_argument("--base", required=True, help="the release's download URL, ending in /")
    p.add_argument("--release-json", type=Path, required=True, help="the release as GitHub's API returns it")
    args = parser.parse_args(argv)
    try:
        if args.command == "gather":
            gather(args.out, args.version, args.artifacts)
            print((args.out / SUMS).read_text(), end="")
            return 0
        problems = verify(args.base, json.loads(args.release_json.read_text()), urlopen)
        for problem in problems:
            print(f"release-assets.py: {problem}", file=sys.stderr)
        if not problems:
            print(f"every asset at {args.base} has the SHA-256 its {SUMS} lists")
        return 1 if problems else 0
    except (AssetError, OSError) as error:
        print(f"release-assets.py: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
