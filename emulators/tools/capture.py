#!/usr/bin/env python3
"""Turn what a RetroPie-Setup module's install and configure did into a package's contents.

RetroPie-Setup installs a module by running its scripts as root on the live system: binaries land
in /opt/retropie/<type>/<module>, and configure edits files that other modules share (a system's
emulators.cfg, es_systems.cfg, retroarch-core-options.cfg) and seeds the frontend user's
configuration. build-module.sh snapshots the filesystem before `install` and after `configure`;
this tool diffs the two and sorts every change (docs/emulators.md#what-a-package-holds):

- files:   dpkg-owned, shipped at their path (the module's own tree, /usr/bin/emulationstation, ...);
- seeds:   user configuration under /opt/retropie/configs and /home/<user>, shipped under
           /usr/share/arcade-retropie/fragments/<package>/seeds and put in place by
           arcade-retropie-config, never over a file someone changed;
- ini:     keys set in a shared ini file, merged by arcade-retropie-config;
- systems: EmulationStation <system> entries, merged into es_systems.cfg the same way.

    capture.py snapshot <out.json> <root>...
    capture.py diff <before.json> <after.json> <stage> --package P --module M [--owned PREFIX]...

Standard library only.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import pwd
import re
import shutil
import stat
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

FORMAT = 1
CONFIGS = "/opt/retropie/configs/"
# RetroPie-Setup's install trees (rp_getInstallPath: $rootdir/<type>/<id>) and its shared shell
# libraries (setupDirectories: $rootdir/lib).
INSTALL_TREE = re.compile(r"^/opt/retropie/(emulators|libretrocores|supplementary|ports|admin|lib)/")
ES_SYSTEMS = "/etc/emulationstation/es_systems.cfg"
SHARED_INI = re.compile(
    r"^/opt/retropie/configs/[^/]+/emulators\.cfg$"
    r"|^/opt/retropie/configs/all/(retroarch-core-options|autoconf)\.cfg$"
)
IGNORED = re.compile(r"\.bak$")
INI_LINE = re.compile(r'^\s*([^#=\s][^=]*?)\s*=\s*"?(.*?)"?\s*$')
SYSTEM_FIELDS = ("name", "fullname", "path", "extension", "command", "platform", "theme")


# --- Snapshots ---


def owner(st: os.stat_result) -> str:
    try:
        return pwd.getpwuid(st.st_uid).pw_name
    except KeyError:
        return str(st.st_uid)


def git_head(path: Path) -> str:
    try:
        return subprocess.run(["git", "-C", str(path.parent), "rev-parse", "HEAD"],
                              check=True, capture_output=True, text=True).stdout.strip()
    except (subprocess.CalledProcessError, FileNotFoundError):
        return ""


def describe(path: Path) -> dict:
    st = path.lstat()
    entry = {"mode": stat.S_IMODE(st.st_mode), "owner": owner(st)}
    if stat.S_ISLNK(st.st_mode):
        entry.update(t="l", target=os.readlink(path))
    elif stat.S_ISDIR(st.st_mode):
        entry.update(t="d")
    elif stat.S_ISREG(st.st_mode):
        entry.update(t="f", sha=hashlib.sha256(path.read_bytes()).hexdigest())
    else:
        entry.update(t="other")
    return entry


def snapshot(roots: list[str], prefix: Path = Path("/")) -> dict[str, dict]:
    """Every path under the roots; a git checkout is one entry (its commit), not its objects."""
    seen: dict[str, dict] = {}
    for root in roots:
        top = prefix / root.lstrip("/")
        if not top.exists() and not top.is_symlink():
            continue
        stack = [top]
        while stack:
            path = stack.pop()
            name = "/" + path.relative_to(prefix).as_posix()
            if path.name == ".git":
                seen[name] = {"t": "git", "commit": git_head(path)}
                continue
            entry = describe(path)
            seen[name] = entry
            if entry["t"] == "d":
                stack.extend(sorted(path.iterdir(), reverse=True))
    return seen


# --- Classifying changes ---


def classify(path: str, owned: list[str]) -> str:
    if IGNORED.search(path):
        return "ignore"
    if path == ES_SYSTEMS:
        return "systems"
    if SHARED_INI.match(path):
        return "ini"
    if INSTALL_TREE.match(path) or any(path == p or path.startswith(p.rstrip("/") + "/") for p in owned):
        return "files"
    if path.startswith(CONFIGS) or path == CONFIGS.rstrip("/") or path.startswith("/home/"):
        return "seed"
    return "files"


def changed(before: dict[str, dict], after: dict[str, dict]) -> list[str]:
    out = []
    for path, entry in after.items():
        old = before.get(path)
        if old is None:
            out.append(path)
        elif entry["t"] == "d" and old["t"] == "d":
            continue  # an existing folder: only its contents count
        elif old != entry:
            out.append(path)
    return sorted(out)


def parse_ini(text: str) -> dict[str, str]:
    values = {}
    for line in text.splitlines():
        match = INI_LINE.match(line)
        if match:
            values[match.group(1)] = match.group(2)
    return values


def ini_entries(path: str, before: str | None, after: str) -> list[dict]:
    """Keys the module set. In a system's emulators.cfg each emulator line is the module's own and
    `default` is set only where none is (addEmulator); every other shared key is a default too
    (setRetroArchCoreOption, addAutoConf set a key only when it is absent)."""
    old, new = parse_ini(before or ""), parse_ini(after)
    entries = []
    for key, value in new.items():
        if old.get(key) == value:
            continue
        if path.endswith("/emulators.cfg"):
            mode = "default-emulator" if key == "default" else "own"
        else:
            mode = "default"
        entries.append({"path": path, "key": key, "value": value, "mode": mode})
    return entries


def parse_systems(text: str | None) -> dict[str, dict]:
    if not text:
        return {}
    systems = {}
    for element in ET.fromstring(text).findall("system"):
        fields = {f: (element.findtext(f) or "") for f in SYSTEM_FIELDS}
        systems[fields["name"]] = fields
    return systems


def system_entries(before: str | None, after: str) -> list[dict]:
    old, new = parse_systems(before), parse_systems(after)
    return [fields for name, fields in sorted(new.items()) if old.get(name) != fields]


# --- Staging ---


def copy_entry(source: Path, target: Path, entry: dict) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    if entry["t"] == "l":
        if target.is_symlink() or target.exists():
            target.unlink()
        os.symlink(entry["target"], target)
    elif entry["t"] == "d":
        target.mkdir(exist_ok=True)
        os.chmod(target, entry["mode"])
    else:
        shutil.copyfile(source, target)
        os.chmod(target, entry["mode"])


def capture(before: dict, after: dict, stage: Path, *, package: str, module: str,
            owned: list[str], live: Path = Path("/"), before_text: dict[str, str] | None = None) -> dict:
    """Write stage/root (dpkg-owned files) and stage/fragment (manifest and seeds); return the manifest.

    before_text holds the contents, before install, of the shared files (ini, es_systems.cfg): a
    snapshot keeps only hashes.
    """
    before_text = before_text or {}
    root, fragment = stage / "root", stage / "fragment"
    manifest: dict = {"format": FORMAT, "package": package, "module": module,
                      "seeds": [], "ini": [], "systems": []}
    sources, notes = [], []
    for path in changed(before, after):
        entry = after[path]
        kind = classify(path, owned)
        live_path = live / path.lstrip("/")
        if entry["t"] == "git":
            sources.append(f"{path[:-len('/.git')]} {entry['commit']}")
            continue
        if entry["t"] == "other" or kind == "ignore":
            notes.append(f"skipped {path} ({entry['t']}, {kind})")
            continue
        if path in before and kind != "ini" and kind != "systems":
            notes.append(f"changed an existing path: {path}")
        if kind == "files":
            copy_entry(live_path, root / path.lstrip("/"), entry)
        elif kind == "seed":
            seed = {"path": path, "type": {"f": "file", "d": "dir", "l": "symlink"}[entry["t"]],
                    "mode": f"{entry['mode']:04o}", "owner": entry["owner"]}
            if entry["t"] == "f":
                seed["sha256"] = entry["sha"]
                copy_entry(live_path, fragment / "seeds" / path.lstrip("/"), entry)
            elif entry["t"] == "l":
                seed["target"] = entry["target"]
            manifest["seeds"].append(seed)
        elif kind == "ini" and entry["t"] == "f":
            manifest["ini"].extend(ini_entries(path, before_text.get(path), live_path.read_text()))
        elif kind == "systems" and entry["t"] == "f":
            manifest["systems"].extend(system_entries(before_text.get(path), live_path.read_text()))
    for path in sorted(set(before) - set(after)):
        notes.append(f"removed: {path}")
    fragment.mkdir(parents=True, exist_ok=True)
    (fragment / "manifest.json").write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n")
    (stage / "sources.txt").write_text("".join(f"{line}\n" for line in sorted(sources)))
    (stage / "notes.txt").write_text("".join(f"{line}\n" for line in notes))
    return manifest


def shared_texts(roots_prefix: Path = Path("/")) -> dict[str, str]:
    """The current contents of every shared file, to hand to capture as `before_text`."""
    texts = {}
    configs = roots_prefix / CONFIGS.lstrip("/")
    candidates = [roots_prefix / ES_SYSTEMS.lstrip("/")]
    if configs.is_dir():
        candidates += sorted(configs.glob("*/*.cfg"))
    for path in candidates:
        name = "/" + path.relative_to(roots_prefix).as_posix()
        if path.is_file() and (name == ES_SYSTEMS or SHARED_INI.match(name)):
            texts[name] = path.read_text()
    return texts


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("snapshot", help="record every path under the roots, and the shared files' contents")
    p.add_argument("out", type=Path)
    p.add_argument("roots", nargs="+")
    p = sub.add_parser("diff", help="stage what changed between two snapshots")
    p.add_argument("before", type=Path)
    p.add_argument("after", type=Path)
    p.add_argument("stage", type=Path)
    p.add_argument("--package", required=True)
    p.add_argument("--module", required=True)
    p.add_argument("--owned", action="append", default=[])
    args = parser.parse_args(argv)

    if args.command == "snapshot":
        args.out.write_text(json.dumps({"paths": snapshot(args.roots), "shared": shared_texts()}))
        return 0
    before, after = json.loads(args.before.read_text()), json.loads(args.after.read_text())
    manifest = capture(before["paths"], after["paths"], args.stage, package=args.package, module=args.module,
                       owned=args.owned, before_text=before["shared"])
    files = sum(1 for p in (args.stage / "root").rglob("*")) if (args.stage / "root").exists() else 0
    print(f"{args.package}: {files} packaged paths, {len(manifest['seeds'])} seeds, "
          f"{len(manifest['ini'])} ini keys, {len(manifest['systems'])} systems")
    sys.stdout.write((args.stage / "notes.txt").read_text())
    return 0


if __name__ == "__main__":
    sys.exit(main())
