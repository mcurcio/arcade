"""Choosing the schema a profile is checked against, checking it, and the last good profile.

docs/agent.md#which-schema-checks-a-profile says why the schema comes from the release the profile
names, and the order the candidates are tried in.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from importlib import resources
from pathlib import Path
from typing import Any, Callable

from arcade_agent import files, versions
from arcade_agent.paths import Paths
from arcade_agent.schema import SchemaError, Validator


class ProfileError(Exception):
    pass


def bundled_schema_text() -> str:
    return resources.files("arcade_agent").joinpath("data/profile.schema.json").read_text(encoding="utf-8")


def parse(data: bytes) -> dict[str, Any]:
    try:
        # utf-8-sig: a profile saved by an editor that writes a byte order mark (Windows Notepad, on
        # the FAT boot partition) is still the owner's profile.
        value = json.loads(data.decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ProfileError(f"not JSON: {error}") from None
    if not isinstance(value, dict):
        raise ProfileError("not a JSON object")
    return value


def validate(profile: dict[str, Any], schema_text: str) -> list[str]:
    try:
        return Validator(json.loads(schema_text)).errors(profile)
    except (json.JSONDecodeError, SchemaError) as error:
        return [f"schema unusable: {error}"]


@dataclass
class SchemaCandidate:
    origin: str  # for the log: "installed", "bundled", "release"
    load: Callable[[], str]


def schema_candidates(profile: dict[str, Any], installed_defaults: str | None, paths: Paths,
                      release_schema: Callable[[str], str]) -> list[SchemaCandidate]:
    """In order: the installed arcade-defaults' schema when it is the named release's; the agent's
    bundled copy when no release is installed yet (first boot); else the named release's own schema,
    fetched from its repository."""
    tag = profile.get("release")
    try:
        wanted = versions.package_version(tag) if isinstance(tag, str) else None
    except ValueError:
        wanted = None
    if wanted is not None and installed_defaults == wanted and paths.installed_schema.exists():
        return [SchemaCandidate("installed", lambda: paths.installed_schema.read_text(encoding="utf-8"))]
    found: list[SchemaCandidate] = []
    if installed_defaults is None:
        found.append(SchemaCandidate("bundled", bundled_schema_text))
    if wanted is not None:
        found.append(SchemaCandidate("release", lambda: release_schema(tag)))
    elif not found:
        # The release field itself is broken; any schema will say so.
        found.append(SchemaCandidate("bundled", bundled_schema_text))
    return found


def check(profile: dict[str, Any], candidates: list[SchemaCandidate]) -> tuple[str, list[str]]:
    """(origin of the schema that decided, errors). Valid if any candidate accepts it."""
    errors: list[str] = []
    origin = "none"
    for candidate in candidates:
        origin = candidate.origin
        try:
            text = candidate.load()
        except Exception as error:  # noqa: BLE001 - a schema we cannot get is reported, not fatal
            errors = [f"cannot get the {candidate.origin} schema: {error}"]
            continue
        errors = validate(profile, text)
        if not errors:
            return origin, []
    return origin, errors


# --- The agent's state on disk ---


def load_last_good(paths: Paths) -> dict[str, Any] | None:
    text = files.read_text(paths.last_good)
    if text is None:
        return None
    try:
        return parse(text.encode())
    except ProfileError:
        return None


def save_last_good(paths: Paths, profile: dict[str, Any]) -> None:
    files.write_atomic(paths.last_good, json.dumps(profile, indent=2, sort_keys=True) + "\n", mode=0o600)


def load_state(paths: Paths) -> dict[str, Any]:
    text = files.read_text(paths.state_file)
    try:
        state = json.loads(text) if text else {}
    except json.JSONDecodeError:
        state = {}
    return state if isinstance(state, dict) else {}


def save_state(paths: Paths, state: dict[str, Any]) -> None:
    files.write_atomic(paths.state_file, json.dumps(state, indent=2, sort_keys=True) + "\n", mode=0o600)


def owned_paths(state: dict[str, Any], paths: Paths) -> set[Path]:
    return {paths.root / p.lstrip("/") for p in state.get("files", []) if isinstance(p, str)}
