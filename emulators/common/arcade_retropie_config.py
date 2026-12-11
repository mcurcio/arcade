#!/usr/bin/python3
"""arcade-retropie-config: put the emulator packages' RetroPie configuration in place.

Each emulator package ships what RetroPie-Setup's configure step would have written as a fragment
in /usr/share/arcade-retropie/fragments/<package>/ (manifest.json and seeds/). This tool, run by
arcade-retropie-common's dpkg trigger whenever a package adds or removes a fragment, makes the
system match the fragments of the packages installed now (docs/emulators.md#configuration-on-the-cabinet):

- seeds (configuration files, folders, symlinks) are created when missing, upgraded only while
  nobody has changed them, and removed with their package only while nobody has changed them;
- shared ini keys (a system's emulators.cfg, retroarch-core-options.cfg, autoconf.cfg) are merged:
  a package's own keys follow it, defaults are set only where no value is;
- /etc/emulationstation/es_systems.cfg is rewritten from the installed packages' systems.

What it wrote is recorded in /var/lib/arcade-retropie/state.json, so a file someone (the owner, the
frontend, arcade-agent) changed is never overwritten or removed. Idempotent; standard library only.

    arcade-retropie-config apply [--root DIR]
"""

from __future__ import annotations

import argparse
import grp
import hashlib
import json
import os
import pwd
import re
import sys
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path

FORMAT = 1
FRAGMENTS = "usr/share/arcade-retropie/fragments"
STATE = "var/lib/arcade-retropie/state.json"
ES_SYSTEMS = "etc/emulationstation/es_systems.cfg"
SYSTEM_FIELDS = ("name", "fullname", "path", "extension", "command", "platform", "theme")
INI_LINE = re.compile(r'^\s*([^#=\s][^=]*?)\s*=\s*"?(.*?)"?\s*$')
# Seeds under these folders sit on the profile's NFS shares once they are mounted
# (docs/profile.md#paths-on-the-cabinet): never write into someone's share from dpkg.
USER = "arcade"  # the frontend user the packages are built for (docs/emulators.md#the-frontend-user)
DATA_FOLDERS = tuple(f"home/{USER}/RetroPie/{name}" for name in ("roms", "BIOS", "saves", "media"))


# Lines put before a seed's own content (docs/emulators.md#configuration-on-the-cabinet). RetroArch
# keeps the first value it reads for a key and reads an #include where it stands, so including
# arcade-defaults' base settings at the top of the main config makes them win over the keys
# RetroPie's seed sets (docs/platform.md#what-the-other-packages-read).
SEED_PREFIX = {
    "/opt/retropie/configs/all/retroarch.cfg":
        b'# arcade: base settings first (arcade-defaults); RetroArch keeps the first value per key.\n'
        b'#include "/usr/share/arcade/retroarch/retroarch.cfg"\n',
}


class ConfigError(Exception):
    pass


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def atomic_write_bytes(path: Path, data: bytes, mode: int) -> None:
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    with os.fdopen(fd, "wb") as handle:
        handle.write(data)
    os.chmod(tmp, mode)
    os.replace(tmp, path)


def atomic_write(path: Path, text: str, mode: int = 0o644) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    with os.fdopen(fd, "w") as handle:
        handle.write(text)
    os.chmod(tmp, mode)
    os.replace(tmp, path)


class Config:
    def __init__(self, root: Path, log=print) -> None:
        self.root = root
        self.log = log
        self.state_path = root / STATE
        self.state = self.load_state()

    def path(self, absolute: str) -> Path:
        return self.root / absolute.lstrip("/")

    def load_state(self) -> dict:
        if self.state_path.exists():
            return json.loads(self.state_path.read_text())
        return {"seeds": {}, "ini": {}}

    def fragments(self) -> list[dict]:
        folder = self.root / FRAGMENTS
        found = []
        for manifest in sorted(folder.glob("*/manifest.json")) if folder.is_dir() else []:
            data = json.loads(manifest.read_text())
            if data.get("format") != FORMAT:
                raise ConfigError(f"{manifest}: fragment format {data.get('format')!r}, this tool reads {FORMAT}; "
                                  "upgrade arcade-retropie-common")
            data["_dir"] = manifest.parent
            found.append(data)
        return found

    def chown(self, path: Path, owner: str) -> None:
        if owner == "root" or os.geteuid() != 0:
            return
        try:
            uid = pwd.getpwnam(owner).pw_uid
            gid = grp.getgrnam(owner).gr_gid if owner in {g.gr_name for g in grp.getgrall()} \
                else pwd.getpwnam(owner).pw_gid
        except KeyError:
            self.log(f"no user {owner}: {path} stays root's")
            return
        os.lchown(path, uid, gid)

    def on_share(self, absolute: str) -> bool:
        rel = absolute.lstrip("/")
        return any(rel.startswith(data + "/") and os.path.ismount(self.root / data) for data in DATA_FOLDERS)

    # --- seeds ---

    def apply_seeds(self, fragments: list[dict]) -> list[str]:
        changed = []
        recorded = self.state["seeds"]
        wanted: dict[str, tuple[dict, dict]] = {}
        for fragment in fragments:
            for seed in fragment["seeds"]:
                if seed["path"] in wanted:
                    other = wanted[seed["path"]][0]
                    if other.get("sha256") != seed.get("sha256") or other.get("target") != seed.get("target"):
                        self.log(f"{seed['path']}: {fragment['package']} and {wanted[seed['path']][1]['package']} "
                                 "seed it differently; the first by package name wins")
                    continue
                wanted[seed["path"]] = (seed, fragment)

        for absolute in sorted(wanted):
            seed, fragment = wanted[absolute]
            if self.on_share(absolute):
                continue
            if self.place_seed(seed, fragment, recorded.get(absolute)):
                changed.append(absolute)
            if self.path(absolute).exists() or self.path(absolute).is_symlink():
                placed = sha256_bytes(self.seed_content(seed, fragment)) if seed["type"] == "file" else None
                recorded[absolute] = {"package": fragment["package"], "type": seed["type"],
                                      "sha256": placed, "target": seed.get("target")}

        self.unwanted = sorted(set(recorded) - set(wanted), key=lambda p: p.count("/"), reverse=True)
        return changed

    def remove_unwanted_seeds(self) -> list[str]:
        """Seeds of packages no longer installed: deepest first, so folders empty out before they go.
        Runs after the ini merge, which may have emptied a system's folder of its emulators.cfg."""
        changed = []
        for absolute in self.unwanted:
            if self.remove_seed(absolute, self.state["seeds"][absolute]):
                changed.append(absolute)
            del self.state["seeds"][absolute]
        return changed

    def place_seed(self, seed: dict, fragment: dict, previous: dict | None) -> bool:
        target = self.path(seed["path"])
        kind = seed["type"]
        if kind == "dir":
            created = not target.is_dir()
            if created:
                if target.is_symlink() or target.exists():
                    self.log(f"{seed['path']}: not a folder, left alone")
                    return False
                target.mkdir(parents=True)
            os.chmod(target, int(seed["mode"], 8))
            self.chown(target, seed["owner"])
            return created
        if kind == "symlink":
            if target.is_symlink() and os.readlink(target) == seed["target"]:
                return False
            if target.is_symlink() or target.exists():
                untouched = previous and target.is_symlink() and os.readlink(target) == previous.get("target")
                if not untouched:
                    return False
                target.unlink()
            target.parent.mkdir(parents=True, exist_ok=True)
            os.symlink(seed["target"], target)
            self.chown(target, seed["owner"])
            return True
        content = self.seed_content(seed, fragment)
        if target.is_file() and not target.is_symlink():
            current = sha256(target)
            if current == sha256_bytes(content):
                return False
            untouched = previous is not None and current == previous.get("sha256")
            if not untouched:
                return False  # someone changed it, or it was there before: theirs
        elif target.exists() or target.is_symlink():
            return False
        target.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_bytes(target, content, int(seed["mode"], 8))
        os.chmod(target, int(seed["mode"], 8))
        self.chown(target, seed["owner"])
        return True

    def seed_content(self, seed: dict, fragment: dict) -> bytes:
        """What a file seed puts on disk: the package's copy, after SEED_PREFIX's lines for its path."""
        data = (fragment["_dir"] / "seeds" / seed["path"].lstrip("/")).read_bytes()
        return SEED_PREFIX.get(seed["path"], b"") + data

    def remove_seed(self, absolute: str, previous: dict) -> bool:
        target = self.path(absolute)
        if previous["type"] == "dir":
            if target.is_dir() and not target.is_symlink() and not any(target.iterdir()):
                target.rmdir()
                return True
            return False
        if previous["type"] == "symlink":
            if target.is_symlink() and os.readlink(target) == previous.get("target"):
                target.unlink()
                return True
            return False
        if target.is_file() and not target.is_symlink() and sha256(target) == previous.get("sha256"):
            target.unlink()
            return True
        return False

    # --- shared ini files ---

    def apply_ini(self, fragments: list[dict]) -> list[str]:
        by_file: dict[str, list[dict]] = {}
        for fragment in fragments:
            for entry in fragment["ini"]:
                by_file.setdefault(entry["path"], []).append(entry)
        changed = []
        for absolute in sorted(set(by_file) | set(self.state["ini"])):
            if self.merge_ini(absolute, by_file.get(absolute, [])):
                changed.append(absolute)
        return changed

    def merge_ini(self, absolute: str, entries: list[dict]) -> bool:
        target = self.path(absolute)
        lines = target.read_text().splitlines() if target.exists() else []
        values = {m.group(1): m.group(2) for m in map(INI_LINE.match, lines) if m}
        managed: dict[str, str] = dict(self.state["ini"].get(absolute, {}))
        own = {e["key"]: e["value"] for e in entries if e["mode"] == "own"}
        defaults: dict[str, list[tuple[str, str]]] = {}
        for e in entries:
            if e["mode"] != "own":
                defaults.setdefault(e["key"], []).append((e["value"], e["mode"]))
        new = dict(values)

        # Keys we wrote that no installed package sets any more go, unless someone changed them.
        for key, value in managed.items():
            if key not in own and key not in defaults and new.get(key) == value:
                del new[key]
        new.update(own)
        # A system's default emulator must name one of its emulators; one that is gone is dropped,
        # as delEmulator does, and a package's default (if any) takes its place.
        if absolute.endswith("/emulators.cfg") and new.get("default") not in (None, *new):
            del new["default"]
        for key, candidates in defaults.items():
            options = [value for value, _ in candidates]
            current = new.get(key)
            if current is None or (current == managed.get(key) and current not in options):
                new[key] = options[0]

        self.state["ini"][absolute] = {k: v for k, v in new.items() if k in own or k in defaults}
        if not self.state["ini"][absolute]:
            del self.state["ini"][absolute]
        if new == values:
            return False
        if not new and absolute.endswith("/emulators.cfg"):
            target.unlink(missing_ok=True)  # no emulators left: as delEmulator does
            return True
        atomic_write(target, render_ini(lines, new))
        self.chown(target, USER)
        return True

    # --- es_systems.cfg ---

    def apply_systems(self, fragments: list[dict]) -> list[str]:
        systems: dict[str, dict] = {}
        for fragment in fragments:
            for system in fragment["systems"]:
                systems.setdefault(system["name"], system)
        if not systems and not self.state.get("systems"):
            return []
        target = self.path("/" + ES_SYSTEMS)
        text = render_systems(systems)
        self.state["systems"] = sorted(systems)
        if target.exists() and target.read_text() == text:
            return []
        atomic_write(target, text)
        return ["/" + ES_SYSTEMS]

    def apply(self) -> list[str]:
        fragments = self.fragments()
        changed = self.apply_seeds(fragments) + self.apply_ini(fragments) + self.apply_systems(fragments)
        changed += self.remove_unwanted_seeds()
        atomic_write(self.state_path, json.dumps(self.state, indent=2, sort_keys=True) + "\n")
        return changed


def render_ini(lines: list[str], values: dict[str, str]) -> str:
    """Keep the file's comments and order; change, drop and append keys as iniSet and iniDel would."""
    out, written = [], set()
    for line in lines:
        match = INI_LINE.match(line)
        if not match:
            out.append(line)
            continue
        key = match.group(1)
        if key in values and key not in written:
            out.append(f'{key} = "{values[key]}"')
            written.add(key)
    out += [f'{key} = "{value}"' for key, value in values.items() if key not in written]
    return "\n".join(out) + "\n"


def render_systems(systems: dict[str, dict]) -> str:
    root = ET.Element("systemList")
    for name in sorted(systems):
        element = ET.SubElement(root, "system")
        for field in SYSTEM_FIELDS:
            ET.SubElement(element, field).text = systems[name].get(field, "")
    ET.indent(root, space="  ")
    return '<?xml version="1.0"?>\n' + ET.tostring(root, encoding="unicode") + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=["apply"])
    parser.add_argument("--root", type=Path, default=Path("/"), help="apply under this folder (tests, image builds)")
    args = parser.parse_args(argv)
    try:
        changed = Config(args.root, log=lambda m: print(f"arcade-retropie-config: {m}", file=sys.stderr)).apply()
    except (ConfigError, OSError, ValueError) as error:
        print(f"arcade-retropie-config: {error}", file=sys.stderr)
        return 1
    print(json.dumps({"tool": "arcade-retropie-config", "changed": changed}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
