#!/usr/bin/env python3
"""The emulator packages' pins: read, check, bump and apply emulators/modules.json.

modules.json pins RetroPie-Setup at a full commit and every module's upstream source at a full
commit, and records each package's version. A package's version must change whenever what it is
built from changes, so each module records `inputs`, a hash of everything its build reads (the
RetroPie-Setup pin, its own entry, the recipe files); `check` fails when the recorded hash is stale
and names the command that bumps it (docs/emulators.md#versions-and-the-inputs-lock).

    pins.py check                      the recorded inputs are current (CI's unit job runs this)
    pins.py matrix                     the build matrix, as a GitHub Actions output line
    pins.py env <module>               shell assignments for build-module.sh
    pins.py apply <retropie-setup>     write the module pins into a RetroPie-Setup checkout
    pins.py bump <module>... | --all   revision + 1 and record inputs, after a recipe change
    pins.py update [<module>...]       follow each upstream branch to its head (network)
    pins.py retropie <commit>          move the RetroPie-Setup pin (network)

Standard library only; `update` and `retropie` also need git.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import shlex
import subprocess
import sys
import tempfile
from pathlib import Path

EMULATORS = Path(__file__).resolve().parent.parent
MODULES_JSON = EMULATORS / "modules.json"

# What each kind of package is built from, besides its modules.json entry and the RetroPie-Setup
# pin. Tests are not inputs: they change no package.
RECIPES = {
    "retropie": ("build", "debian", "tools"),
    "common": ("build", "common", "tools"),
}
NOT_INPUTS = re.compile(r"(^|/)(tests|__pycache__)(/|$)|\.pyc$")
FULL_COMMIT = re.compile(r"^[0-9a-f]{40}$")
REPO_LINE = re.compile(r'^rp_module_repo="([^"]*)"', re.MULTILINE)
PACKAGE_NAME = re.compile(r"^arcade-[a-z0-9][a-z0-9.+-]*$")
UPSTREAM_VERSION = re.compile(r"^[0-9][0-9a-z.+~]*$")


class PinError(Exception):
    """modules.json, or a RetroPie-Setup checkout, is not what the build expects."""


def load(path: Path = MODULES_JSON) -> dict:
    data = json.loads(path.read_text())
    validate(data)
    return data


def save(data: dict, path: Path = MODULES_JSON) -> None:
    validate(data)
    path.write_text(json.dumps(data, indent=2) + "\n")


def validate(data: dict) -> None:
    retropie = data["retropie_setup"]
    if not FULL_COMMIT.match(retropie["commit"]):
        raise PinError("retropie_setup.commit must be a full 40-character commit")
    seen: set[str] = set()
    for entry in data["modules"]:
        module = entry["module"]
        if module in seen:
            raise PinError(f"{module}: listed twice")
        seen.add(module)
        if entry.get("kind", "retropie") not in RECIPES:
            raise PinError(f"{module}: unknown kind {entry.get('kind')!r}")
        if not PACKAGE_NAME.match(entry["package"]):
            raise PinError(f"{module}: package {entry['package']!r} is not an arcade-* package name")
        if not UPSTREAM_VERSION.match(entry["version"]):
            raise PinError(f"{module}: version {entry['version']!r} is not a Debian upstream version")
        if not isinstance(entry["revision"], int) or entry["revision"] < 1:
            raise PinError(f"{module}: revision must be a positive integer")
        for pinned, pin in entry.get("pins", {}).items():
            if not FULL_COMMIT.match(pin["commit"]):
                raise PinError(f"{module}: the pin of {pinned} must be a full 40-character commit")


def module(data: dict, name: str) -> dict:
    for entry in data["modules"]:
        if entry["module"] == name:
            return entry
    raise PinError(f"no module {name!r} in modules.json")


def package_version(entry: dict) -> str:
    """`<upstream>+arcade<N>` (docs/emulators.md#versions-and-the-inputs-lock)."""
    return f"{entry['version']}+arcade{entry['revision']}"


def recipe_files(kind: str, root: Path = EMULATORS) -> dict[str, str]:
    files = {}
    for folder in RECIPES[kind]:
        for path in sorted((root / folder).rglob("*")):
            rel = path.relative_to(root).as_posix()
            if path.is_file() and not NOT_INPUTS.search(rel):
                files[rel] = hashlib.sha256(path.read_bytes()).hexdigest()
    return files


def inputs(data: dict, entry: dict, root: Path = EMULATORS) -> str:
    """A hash of everything the module's package is built from, except its own revision."""
    own = {k: v for k, v in entry.items() if k not in ("revision", "inputs")}
    material = {
        "retropie_setup": data["retropie_setup"],
        "platform": data["platform"],
        "entry": own,
        "recipe": recipe_files(entry.get("kind", "retropie"), root),
    }
    canonical = json.dumps(material, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()[:16]


def stale(data: dict, root: Path = EMULATORS) -> list[str]:
    return [e["module"] for e in data["modules"] if e.get("inputs") != inputs(data, e, root)]


def cache_key(data: dict, entry: dict) -> str:
    """The actions/cache key of a module's .debs: the pin, the module, its version and its inputs."""
    return "-".join([
        "emulators-v1", entry["module"], data["retropie_setup"]["commit"][:12],
        package_version(entry), entry["inputs"],
    ])


def matrix(data: dict) -> list[dict]:
    return [
        {
            "module": e["module"],
            "package": e["package"],
            "version": package_version(e),
            "optional": bool(e.get("optional", False)),
            "cache_key": cache_key(data, e),
        }
        for e in data["modules"]
    ]


def shell_env(data: dict, entry: dict) -> str:
    values = {
        "MODULE": entry["module"],
        "KIND": entry.get("kind", "retropie"),
        "PACKAGE": entry["package"],
        "VERSION": package_version(entry),
        "OPTIONAL": "1" if entry.get("optional") else "0",
        "DEPENDS": ", ".join(entry.get("depends", [])),
        "OWNED": " ".join(entry.get("owned", [])),
        "RETROPIE_URL": data["retropie_setup"]["url"],
        "RETROPIE_COMMIT": data["retropie_setup"]["commit"],
        "RETROPIE_PLATFORM": data["platform"],
    }
    return "".join(f"{key}={shlex.quote(value)}\n" for key, value in values.items())


# --- Applying pins to a RetroPie-Setup checkout ---


def module_script(retropie: Path, module_id: str) -> Path:
    found = sorted((retropie / "scriptmodules").glob(f"*/{module_id}.sh"))
    if len(found) != 1:
        raise PinError(f"RetroPie-Setup has {len(found)} scriptmodules named {module_id}.sh, not one")
    return found[0]


def pin_repo_line(text: str, module_id: str, pin: dict) -> str:
    """Set the commit field of a scriptmodule's rp_module_repo ("git URL BRANCH COMMIT").

    RetroPie-Setup's own pinning mechanism: gitPullOrClone checks out that commit. The URL must still
    be the pinned one, so a module RetroPie-Setup moved to another repository fails loudly instead of
    building whatever the new URL serves at the old commit.
    """
    match = REPO_LINE.search(text)
    if not match:
        raise PinError(f"{module_id}: no rp_module_repo line")
    fields = match.group(1).split()
    if len(fields) < 2 or fields[0] != "git":
        raise PinError(f"{module_id}: rp_module_repo is not a git repository: {match.group(1)!r}")
    if fields[1].rstrip("/").lower() != pin["url"].rstrip("/").lower():
        raise PinError(f"{module_id}: RetroPie-Setup builds it from {fields[1]}, the pin names {pin['url']}; "
                       "run pins.py update after reviewing the change")
    branch = fields[2] if len(fields) > 2 else "master"
    line = f'rp_module_repo="git {fields[1]} {branch} {pin["commit"]}"'
    return text[:match.start()] + line + text[match.end():]


def apply(data: dict, retropie: Path) -> list[str]:
    applied = []
    for entry in data["modules"]:
        for module_id, pin in sorted(entry.get("pins", {}).items()):
            script = module_script(retropie, module_id)
            script.write_text(pin_repo_line(script.read_text(), module_id, pin))
            applied.append(f"{module_id} {pin['commit']}")
    return applied


# --- Following upstream (network) ---


def git(*args: str, cwd: Path | None = None) -> str:
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def snapshot_version(base: str, date: str, commit: str) -> str:
    """`<base>+git<YYYYMMDD>.<short>`: sorts by date within a base, names the commit."""
    return f"{base}+git{date}.{commit[:7]}"


def release_base(tag: str) -> str:
    match = re.match(r"^v?(\d+(?:\.\d+)*)$", tag)
    return match.group(1) if match else "0"


def describe(url: str, branch: str, commit: str) -> tuple[str, str]:
    """(base, date) of a commit: its nearest release tag and its commit date, from a treeless clone."""
    with tempfile.TemporaryDirectory() as tmp:
        git("clone", "--quiet", "--filter=tree:0", "--no-checkout", "--single-branch", "--branch", branch, url, tmp)
        date = git("log", "-1", "--format=%cd", "--date=format:%Y%m%d", commit, cwd=Path(tmp))
        try:
            tag = git("describe", "--tags", "--abbrev=0", commit, cwd=Path(tmp))
        except subprocess.CalledProcessError:
            tag = ""
    return release_base(tag), date


def resolve_branch(url: str, branch: str) -> str:
    out = git("ls-remote", url, f"refs/heads/{branch}")
    if not out:
        raise PinError(f"{url} has no branch {branch}")
    return out.split()[0]


def retropie_version(retropie: Path) -> str:
    match = re.search(r'^__version="([^"]+)"', (retropie / "retropie_packages.sh").read_text(), re.MULTILINE)
    if not match:
        raise PinError("retropie_packages.sh sets no __version")
    return match.group(1)


def record(data: dict, entry: dict, *, new_version: str | None = None) -> None:
    if new_version is not None and new_version != entry["version"]:
        entry["version"] = new_version
        entry["revision"] = 1
    elif entry.get("inputs") != inputs(data, entry):
        entry["revision"] += 1
    entry["inputs"] = inputs(data, entry)


def follows_retropie(entry: dict) -> bool:
    """runcommand and the common package are RetroPie-Setup's own files: their upstream is its pin."""
    return entry["module"] not in entry.get("pins", {})


def cmd_update(data: dict, names: list[str]) -> None:
    for entry in data["modules"]:
        if names and entry["module"] not in names:
            continue
        for pin in entry.get("pins", {}).values():
            pin["commit"] = resolve_branch(pin["url"], pin["branch"])
        new_version = None
        if not follows_retropie(entry):
            own = entry["pins"][entry["module"]]
            base, date = describe(own["url"], own["branch"], own["commit"])
            new_version = snapshot_version(entry.get("base") or base, date, own["commit"])
        record(data, entry, new_version=new_version)
        print(f"{entry['module']}: {package_version(entry)}")


def cmd_retropie(data: dict, commit: str) -> None:
    retropie = data["retropie_setup"]
    with tempfile.TemporaryDirectory() as tmp:
        git("clone", "--quiet", "--filter=blob:none", retropie["url"], tmp)
        git("checkout", "--quiet", commit, cwd=Path(tmp))
        full = git("rev-parse", "HEAD", cwd=Path(tmp))
        date = git("log", "-1", "--format=%cd", "--date=format:%Y%m%d", full, cwd=Path(tmp))
        version = retropie_version(Path(tmp))
    retropie.update({"commit": full, "version": version, "date": date})
    for entry in data["modules"]:
        new_version = snapshot_version(version, date, full) if follows_retropie(entry) else None
        record(data, entry, new_version=new_version)
        print(f"{entry['module']}: {package_version(entry)}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("check")
    sub.add_parser("matrix")
    p = sub.add_parser("env")
    p.add_argument("module")
    p = sub.add_parser("apply")
    p.add_argument("retropie", type=Path)
    p = sub.add_parser("bump")
    p.add_argument("modules", nargs="*")
    p.add_argument("--all", action="store_true")
    p = sub.add_parser("update")
    p.add_argument("modules", nargs="*")
    p = sub.add_parser("retropie")
    p.add_argument("commit")
    args = parser.parse_args(argv)

    try:
        data = load()
        if args.command == "check":
            behind = stale(data)
            for name in behind:
                print(f"{name}: its inputs changed since its version was recorded; run "
                      f"`python3 emulators/tools/pins.py bump {name}` (docs/emulators.md#versions-and-the-inputs-lock)",
                      file=sys.stderr)
            return 1 if behind else 0
        if args.command == "matrix":
            print("matrix=" + json.dumps(matrix(data), separators=(",", ":")))
            return 0
        if args.command == "env":
            print(shell_env(data, module(data, args.module)), end="")
            return 0
        if args.command == "apply":
            for line in apply(data, args.retropie):
                print(f"pinned {line}")
            return 0
        if args.command == "bump":
            names = [e["module"] for e in data["modules"]] if args.all else args.modules
            if not names:
                parser.error("bump needs module names or --all")
            for name in names:
                entry = module(data, name)
                entry["revision"] += 1
                entry["inputs"] = inputs(data, entry)
                print(f"{name}: {package_version(entry)}")
        elif args.command == "update":
            cmd_update(data, args.modules)
        elif args.command == "retropie":
            cmd_retropie(data, args.commit)
        save(data)
        return 0
    except (PinError, KeyError, subprocess.CalledProcessError) as error:
        print(f"pins.py: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
