#!/usr/bin/env python3
"""Released emulator versions are canonical (docs/emulators.md#from-a-published-release).

    fetch-released-deb.py fetch <package> <version> <out dir>
    fetch-released-deb.py check <dir>

Both read every published `vX.Y.Z` release of $GITHUB_REPOSITORY (default mcurcio/arcade), newest
first. For each release they verify `InRelease` with the committed stable key
(release/keys/arcade-archive-keyring.asc, through gpgv) and `Packages` against its signed SHA-256.

`fetch` takes <package> at exactly <version> from the newest release that lists it, checks the .deb
against `Packages` and writes it to <out dir>/<package>_<version>_<arch>.deb.
`check` reads every .deb under <dir> and compares each whose package and version a release lists
with that release's signed SHA-256.

Exit codes, which the workflows act on:
  0  fetched / every package that a release lists is that release's bytes
  1  no release holds that version (fetch) / some package differs from a release's (check)
  2  a release does not verify (never a hit, and never a reason to build instead)
  3  GitHub could not be reached, after retries (likewise)

A released version is canonical: those are bytes main itself built, signed and published, so a
version is never built a second time once it is released, and no other bytes ever ship under it.
Standard library only, plus gpg's gpgv and dpkg-deb.
"""

from __future__ import annotations

import argparse
import hashlib
import http.client
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Iterator
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
STABLE_KEY = ROOT / "release" / "keys" / "arcade-archive-keyring.asc"
RELEASE_TAG = re.compile(r"^v[0-9]+\.[0-9]+\.[0-9]+$")
ATTEMPTS = 5
PAGE = 100


class VerifyError(Exception):
    """A release's files do not verify: never use them."""


class TransportError(Exception):
    """GitHub did not answer, after retries: nothing is known about the releases."""


def get(url: str, token: str = "", attempts: int = ATTEMPTS, sleep: Callable[[float], None] = time.sleep) -> bytes:
    """The body at `url`, retrying what may be transient (a timeout, a reset, 408, 429, a 5xx)."""
    headers = {"User-Agent": "arcade-fetch-released-deb"}
    if token and url.startswith("https://api.github.com/"):
        headers["Authorization"] = f"Bearer {token}"
    last = ""
    for attempt in range(attempts):
        if attempt:
            sleep(2**attempt)
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=60) as response:
                return response.read()
        except urllib.error.HTTPError as error:
            # A published release always carries its index files: one missing is a release that does
            # not verify, not a network problem.
            if error.code == 404:
                raise VerifyError(f"{url}: 404 Not Found") from error
            if error.code not in (408, 429) and error.code < 500:
                raise TransportError(f"{url}: HTTP {error.code}") from error
            last = f"HTTP {error.code}"
        except (urllib.error.URLError, http.client.HTTPException, TimeoutError, ConnectionError) as error:
            last = str(error)
    raise TransportError(f"{url}: {last} ({attempts} attempts)")


def release_tags(listing: list[dict]) -> list[str]:
    """Every published vX.Y.Z tag, newest first (never a draft or a preview)."""
    tags = [r for r in listing if not r.get("draft") and RELEASE_TAG.match(r.get("tag_name", ""))]
    tags.sort(key=lambda r: r.get("published_at") or "", reverse=True)
    return [r["tag_name"] for r in tags]


def list_releases(repo: str, token: str, fetch: Callable[[str, str], bytes] = get) -> list[dict]:
    """Every release of `repo`, page by page."""
    out: list[dict] = []
    page = 1
    while True:
        batch = json.loads(fetch(f"https://api.github.com/repos/{repo}/releases?per_page={PAGE}&page={page}", token))
        out.extend(batch)
        if len(batch) < PAGE:
            return out
        page += 1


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


def base_url(repo: str, tag: str) -> str:
    return f"https://github.com/{repo}/releases/download/{tag}/"


def verified_packages(repo: str, tag: str, token: str = "", fetch: Callable[[str, str], bytes] = get) -> str:
    """One release's Packages, once InRelease verifies with the stable key and lists its SHA-256."""
    base = base_url(repo, tag)
    release_text = verified_release(fetch(base + "InRelease", token), STABLE_KEY)
    packages = fetch(base + "Packages", token)
    if hashlib.sha256(packages).hexdigest() != signed_sha256(release_text, "Packages"):
        raise VerifyError(f"{tag}: Packages does not match its signed SHA-256")
    return packages.decode()


def releases(repo: str, token: str, fetch: Callable[[str, str], bytes] = get) -> Iterator[tuple[str, str]]:
    """(tag, verified Packages) for every published release, newest first."""
    for tag in release_tags(list_releases(repo, token, fetch)):
        yield tag, verified_packages(repo, tag, token, fetch)


def fetch(repo: str, package: str, version: str, out: Path, token: str = "",
          getter: Callable[[str, str], bytes] = get) -> tuple[Path, str] | None:
    for tag, packages in releases(repo, token, getter):
        fields = find_package(packages, package, version)
        if fields is None:
            continue
        filename = fields.get("Filename", "")
        if not re.fullmatch(r"[A-Za-z0-9._-]+\.deb", filename):
            raise VerifyError(f"{tag}: {package} has the Filename {filename!r}, not a bare asset name")
        deb = getter(base_url(repo, tag) + filename, token)
        if hashlib.sha256(deb).hexdigest() != fields.get("SHA256"):
            raise VerifyError(f"{tag}: {filename} does not match the SHA-256 in Packages")
        out.mkdir(parents=True, exist_ok=True)
        path = out / f"{package}_{version}_{fields.get('Architecture', 'all')}.deb"
        path.write_bytes(deb)
        return path, tag
    return None


def released_hashes(repo: str, token: str = "",
                    getter: Callable[[str, str], bytes] = get) -> dict[tuple[str, str], tuple[str, str]]:
    """(package, version) -> (SHA-256, newest tag) over every release; two releases that disagree fail."""
    out: dict[tuple[str, str], tuple[str, str]] = {}
    for tag, packages in releases(repo, token, getter):
        for fields in stanzas(packages):
            name = (fields.get("Package", ""), fields.get("Version", ""))
            sha = fields.get("SHA256", "")
            if name in out and out[name][0] != sha:
                raise VerifyError(f"{name[0]} {name[1]} has other bytes in {tag} than in {out[name][1]}")
            out.setdefault(name, (sha, tag))
    return out


def deb_identity(path: Path) -> tuple[str, str, str]:
    """(Package, Version, SHA-256) of one .deb."""
    def field(name: str) -> str:
        return subprocess.run(["dpkg-deb", "--field", str(path), name], check=True, capture_output=True,
                              text=True).stdout.strip()
    return field("Package"), field("Version"), hashlib.sha256(path.read_bytes()).hexdigest()


def check(debs: list[tuple[str, str, str]], released: dict[tuple[str, str], tuple[str, str]]) -> list[str]:
    """One line per package; a line starting with DIFFERS is a version shipped under other bytes."""
    lines = []
    for package, version, sha in sorted(debs):
        hit = released.get((package, version))
        if hit is None:
            lines.append(f"{package} {version}: in no release")
        elif hit[0] == sha:
            lines.append(f"{package} {version}: the bytes of {hit[1]}")
        else:
            lines.append(f"DIFFERS {package} {version}: {sha}, but {hit[1]} published {hit[0]}")
    return lines


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    p_fetch = sub.add_parser("fetch")
    p_fetch.add_argument("package")
    p_fetch.add_argument("version")
    p_fetch.add_argument("out", type=Path)
    p_check = sub.add_parser("check")
    p_check.add_argument("dir", type=Path)
    args = parser.parse_args(argv)
    repo = os.environ.get("GITHUB_REPOSITORY", "mcurcio/arcade")
    token = os.environ.get("GH_TOKEN", "")
    try:
        if args.command == "fetch":
            found = fetch(repo, args.package, args.version, args.out, token)
            if found is None:
                print(f"fetch-released-deb: no release holds {args.package} {args.version}", file=sys.stderr)
                return 1
            print(f"{found[0]} (from release {found[1]})")
            return 0
        debs = [deb_identity(path) for path in sorted(args.dir.rglob("*.deb"))]
        if not debs:
            raise VerifyError(f"{args.dir} holds no .deb")
        lines = check(debs, released_hashes(repo, token))
        print("\n".join(lines))
        return 1 if any(line.startswith("DIFFERS") for line in lines) else 0
    except TransportError as error:
        print(f"fetch-released-deb: {error}", file=sys.stderr)
        return 3
    except (VerifyError, OSError, ValueError, subprocess.CalledProcessError) as error:
        print(f"fetch-released-deb: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
