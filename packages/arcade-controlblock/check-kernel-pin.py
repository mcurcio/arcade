#!/usr/bin/python3 -I
"""Check kernel.pref's pinned version against Raspberry Pi's trixie archive (docs/platform.md#the-kernel-pin).

    python3 -I packages/arcade-controlblock/check-kernel-pin.py [PACKAGES-FILE]

Fails when a pinned package is not in the archive at the pinned version (apt could not install
what the pin names). When the archive's newest version is another one, it prints a GitHub Actions
warning saying so, without failing: moving the pin is a decision taken after testing the new kernel.
PACKAGES-FILE is a Packages index (plain text) to read instead of downloading one, for tests and
offline runs. Standard library only.
"""

from __future__ import annotations

import functools
import gzip
import sys
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
PREFERENCES = HERE / "kernel.pref"
PACKAGES_URL = "https://archive.raspberrypi.com/debian/dists/trixie/main/binary-arm64/Packages.gz"


def stanzas(text: str) -> list[dict[str, str]]:
    """deb822 paragraphs as {field: value}; continuation lines and comments dropped."""
    out: list[dict[str, str]] = []
    current: dict[str, str] = {}
    for line in text.splitlines():
        if not line.strip():
            if current:
                out.append(current)
            current = {}
        elif line.startswith("#") or line[0] in " \t":
            continue
        elif ":" in line:
            key, value = line.split(":", 1)
            current[key.strip()] = value.strip()
    if current:
        out.append(current)
    return out


def read_pin(text: str) -> tuple[list[str], str]:
    """The packages and the version of the one apt preferences stanza."""
    (stanza,) = stanzas(text)
    kind, _, version = stanza["Pin"].partition(" ")
    if kind != "version" or not version:
        raise ValueError(f"expected 'Pin: version <v>', got {stanza['Pin']!r}")
    return stanza["Package"].split(), version


def archive_versions(text: str, packages: list[str]) -> dict[str, set[str]]:
    found: dict[str, set[str]] = {name: set() for name in packages}
    for stanza in stanzas(text):
        if stanza.get("Package") in found:
            found[stanza["Package"]].add(stanza["Version"])
    return found


def newest(versions: set[str]) -> str:
    """The highest version, by dpkg's comparison (apt_pkg is not in the standard library)."""
    return max(versions, key=dpkg_key)


def _order(char: str | None) -> int:
    """dpkg's order(): end and digits 0, letters first, then other characters; ~ before everything."""
    if char is None or char.isdigit():
        return 0
    if char == "~":
        return -1
    if char.isalpha():
        return ord(char)
    return ord(char) + 256


def verrevcmp(a: str, b: str) -> int:
    """dpkg's verrevcmp(): compare one part (upstream version or revision) of two versions."""
    i = j = 0
    while i < len(a) or j < len(b):
        while (i < len(a) and not a[i].isdigit()) or (j < len(b) and not b[j].isdigit()):
            ac = _order(a[i] if i < len(a) else None)
            bc = _order(b[j] if j < len(b) else None)
            if ac != bc:
                return ac - bc
            i += 1
            j += 1
        while i < len(a) and a[i] == "0":
            i += 1
        while j < len(b) and b[j] == "0":
            j += 1
        first_diff = 0
        while i < len(a) and a[i].isdigit() and j < len(b) and b[j].isdigit():
            if not first_diff:
                first_diff = ord(a[i]) - ord(b[j])
            i += 1
            j += 1
        if i < len(a) and a[i].isdigit():
            return 1
        if j < len(b) and b[j].isdigit():
            return -1
        if first_diff:
            return first_diff
    return 0


def compare_versions(a: str, b: str) -> int:
    """dpkg --compare-versions as a cmp function: epoch, then upstream version, then revision."""
    def split(version: str) -> tuple[int, str, str]:
        epoch, _, rest = version.partition(":") if ":" in version else ("0", "", version)
        upstream, _, revision = rest.rpartition("-") if "-" in rest else (rest, "", "")
        return int(epoch), upstream, revision

    ea, ua, ra = split(a)
    eb, ub, rb = split(b)
    if ea != eb:
        return ea - eb
    return verrevcmp(ua, ub) or verrevcmp(ra, rb)


dpkg_key = functools.cmp_to_key(compare_versions)


def check(preferences: str, packages_index: str) -> tuple[list[str], list[str]]:
    """(errors, warnings) for the pin against an archive's Packages index."""
    names, version = read_pin(preferences)
    errors: list[str] = []
    warnings: list[str] = []
    for name, versions in archive_versions(packages_index, names).items():
        if not versions:
            # linux-headers-rpi-2712 is pinned so that headers, if installed, follow the kernel; a
            # missing one cannot be installed at all, which the pin does not need.
            (errors if name.startswith("linux-image") else warnings).append(f"{name} is not in the archive")
            continue
        if version not in versions:
            errors.append(f"{name} {version} is not in the archive (it has {', '.join(sorted(versions, key=dpkg_key))})")
        top = newest(versions)
        if top != version:
            warnings.append(f"{name}: the archive's newest is {top}, the pin is {version}")
    return errors, warnings


def main(argv: list[str]) -> int:
    if argv:
        index = Path(argv[0]).read_text(encoding="utf-8")
    else:
        with urllib.request.urlopen(PACKAGES_URL, timeout=60) as response:
            index = gzip.decompress(response.read()).decode("utf-8")
    names, version = read_pin(PREFERENCES.read_text(encoding="utf-8"))
    errors, warnings = check(PREFERENCES.read_text(encoding="utf-8"), index)
    for warning in warnings:
        print(f"::warning title=kernel pin::{warning}")
    for error in errors:
        print(f"::error title=kernel pin::{error}")
    if not errors:
        print(f"kernel pin: {' '.join(names)} {version} is in the archive")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
