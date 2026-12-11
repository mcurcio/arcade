#!/usr/bin/env python3
"""Fetch an emulator package from a published release, verified (docs/emulators.md#from-a-published-release).

    fetch-released-deb.py <package> <version> <out dir> [--releases 3]

Looks through the newest published `vX.Y.Z` releases of $GITHUB_REPOSITORY (default
mcurcio/arcade). In the first whose apt repository lists exactly <package> at <version>, it verifies
`InRelease` with the committed stable key (release/keys/arcade-archive-keyring.asc, through gpgv),
checks `Packages` against the signed SHA-256 and the .deb against `Packages`, and writes the .deb
to <out dir>/<package>_<version>_<arch>.deb. Exit 0 with the path printed when it fetched one, 1
when no release holds that version, 2 on any failure to verify (which is never a hit).

A released version is canonical: these are bytes main itself built, signed and published, so a
version is never built a second time once it is released. Standard library only, plus gpg's gpgv.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
STABLE_KEY = ROOT / "release" / "keys" / "arcade-archive-keyring.asc"
RELEASE_TAG = re.compile(r"^v[0-9]+\.[0-9]+\.[0-9]+$")


class VerifyError(Exception):
    """A release's files do not verify: never use them."""


def get(url: str, token: str = "") -> bytes:
    headers = {"User-Agent": "arcade-fetch-released-deb"}
    if token and url.startswith("https://api.github.com/"):
        headers["Authorization"] = f"Bearer {token}"
    with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=60) as response:
        return response.read()


def release_tags(listing: list[dict], count: int) -> list[str]:
    """The newest `count` published vX.Y.Z tags, newest first (never a draft or a preview)."""
    tags = [r for r in listing if not r.get("draft") and RELEASE_TAG.match(r.get("tag_name", ""))]
    tags.sort(key=lambda r: r.get("published_at") or "", reverse=True)
    return [r["tag_name"] for r in tags[:count]]


def stanzas(text: str) -> list[dict[str, str]]:
    out = []
    for block in text.split("\n\n"):
        fields: dict[str, str] = {}
        key = ""
        for line in block.splitlines():
            if line[:1].isspace() and key:
                fields[key] += "\n" + line.strip()
            elif ":" in line:
                key, value = line.split(":", 1)
                fields[key] = value.strip()
        if fields:
            out.append(fields)
    return out


def signed_sha256(release_text: str, name: str) -> str:
    """The SHA-256 the signed Release lists for one index file."""
    for fields in stanzas(release_text):
        for line in fields.get("SHA256", "").splitlines():
            parts = line.split()
            if len(parts) == 3 and parts[2] == name:
                return parts[0]
    raise VerifyError(f"the signed Release lists no SHA-256 for {name}")


def find_package(packages_text: str, package: str, version: str) -> dict[str, str] | None:
    for fields in stanzas(packages_text):
        if fields.get("Package") == package and fields.get("Version") == version:
            return fields
    return None


def verified_release(inrelease: bytes, keyring_asc: Path) -> str:
    """The text of InRelease once gpgv has checked its signature against the stable key alone."""
    with tempfile.TemporaryDirectory() as tmp:
        keyring = Path(tmp) / "stable.gpg"
        subprocess.run(["gpg", "--batch", "--yes", "--quiet", "--dearmor", "--output", str(keyring), str(keyring_asc)],
                       check=True, env={**os.environ, "GNUPGHOME": tmp})
        signed = Path(tmp) / "InRelease"
        signed.write_bytes(inrelease)
        result = subprocess.run(["gpgv", "--keyring", str(keyring), "--output", "-", str(signed)],
                                capture_output=True)
        if result.returncode != 0:
            raise VerifyError(f"InRelease does not verify with the stable key: {result.stderr.decode(errors='replace')}")
        return result.stdout.decode()


def fetch(repo: str, tag: str, package: str, version: str, out: Path, token: str = "") -> Path | None:
    base = f"https://github.com/{repo}/releases/download/{tag}/"
    release_text = verified_release(get(base + "InRelease"), STABLE_KEY)
    packages = get(base + "Packages")
    if hashlib.sha256(packages).hexdigest() != signed_sha256(release_text, "Packages"):
        raise VerifyError(f"{tag}: Packages does not match its signed SHA-256")
    fields = find_package(packages.decode(), package, version)
    if fields is None:
        return None
    filename = fields.get("Filename", "")
    if not re.fullmatch(r"[A-Za-z0-9._-]+\.deb", filename):
        raise VerifyError(f"{tag}: {package} has the Filename {filename!r}, not a bare asset name")
    deb = get(base + filename)
    if hashlib.sha256(deb).hexdigest() != fields.get("SHA256"):
        raise VerifyError(f"{tag}: {filename} does not match the SHA-256 in Packages")
    out.mkdir(parents=True, exist_ok=True)
    path = out / f"{package}_{version}_{fields.get('Architecture', 'all')}.deb"
    path.write_bytes(deb)
    return path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("package")
    parser.add_argument("version")
    parser.add_argument("out", type=Path)
    parser.add_argument("--releases", type=int, default=3)
    args = parser.parse_args(argv)
    repo = os.environ.get("GITHUB_REPOSITORY", "mcurcio/arcade")
    token = os.environ.get("GH_TOKEN", "")
    try:
        listing = json.loads(get(f"https://api.github.com/repos/{repo}/releases?per_page=30", token))
        for tag in release_tags(listing, args.releases):
            path = fetch(repo, tag, args.package, args.version, args.out, token)
            if path is not None:
                print(f"{path} (from release {tag})")
                return 0
    except (VerifyError, OSError, ValueError, subprocess.CalledProcessError) as error:
        print(f"fetch-released-deb: {error}", file=sys.stderr)
        return 2
    print(f"fetch-released-deb: no release holds {args.package} {args.version}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
