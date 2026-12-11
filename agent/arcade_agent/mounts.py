"""NFS mount units for the profile's shares (docs/agent.md#nfs-mounts)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from arcade_agent.paths import Paths

MOUNTS = ("roms", "bios", "saves", "media")
# ROMs and BIOS files are only read; saves and media are written by RetroArch and scrapers.
DEFAULT_OPTIONS = {"roms": "ro", "bios": "ro", "saves": "rw", "media": "rw"}


def escape_path(path: str) -> str:
    """`systemd-escape --path`: the unit name systemd requires for a mount at `path`."""
    trimmed = path.strip("/")
    if not trimmed:
        return "-"
    out = []
    for i, ch in enumerate(trimmed):
        if ch == "/":
            out.append("-")
        elif ch.isascii() and (ch.isalnum() or ch in ":_") or (ch == "." and i > 0):
            out.append(ch)
        else:
            out.extend(f"\\x{b:02x}" for b in ch.encode())
    return "".join(out)


def unit_name(paths: Paths, mount: str) -> str:
    return escape_path(paths.on_device(paths.mount_point(mount))) + ".mount"


def unit_text(paths: Paths, mount: str, spec: dict[str, Any]) -> str:
    where = paths.on_device(paths.mount_point(mount))
    options = spec.get("options") or DEFAULT_OPTIONS[mount]
    return (
        "# Written by arcade-agent from the profile's mounts; edits are overwritten.\n"
        "[Unit]\n"
        f"Description=arcade {mount} share\n"
        "Wants=network-online.target\n"
        "After=network-online.target\n"
        "\n"
        "[Mount]\n"
        f"What={spec['source']}\n"
        f"Where={where}\n"
        "Type=nfs\n"
        f"Options={options}\n"
        "TimeoutSec=30\n"
        "\n"
        "[Install]\n"
        "WantedBy=remote-fs.target\n"
    )


def desired_units(profile: dict[str, Any], paths: Paths) -> dict[Path, str]:
    units: dict[Path, str] = {}
    for mount, spec in sorted(profile.get("mounts", {}).items()):
        if mount in MOUNTS and isinstance(spec, dict) and "source" in spec:
            units[paths.unit_dir / unit_name(paths, mount)] = unit_text(paths, mount, spec)
    return units


def is_mount_unit(path: Path, paths: Paths) -> bool:
    return path.parent == paths.unit_dir and path.name in {unit_name(paths, m) for m in MOUNTS}
