"""Desired file contents as data, and the one place that writes them.

A render produces `{path: content}`; `plan` compares it with the disk and with the files the agent
wrote last time (its state), so a file the agent no longer wants is removed and a file it never wrote
is never removed. Writes are atomic (temporary file, fsync, rename) so a power cut leaves the old or
the new file, never half of one.
"""

from __future__ import annotations

import os
import tempfile
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class FilePlan:
    write: dict[Path, str] = field(default_factory=dict)
    remove: list[Path] = field(default_factory=list)
    unchanged: list[Path] = field(default_factory=list)

    @property
    def changed(self) -> list[Path]:
        return sorted(self.write) + sorted(self.remove)


def read_text(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None


def plan(desired: dict[Path, str], previously_owned: set[Path], allowed_roots: list[Path]) -> FilePlan:
    """What to write and remove. Only paths under `allowed_roots` are ever touched (safety rule)."""
    result = FilePlan()
    for path, content in sorted(desired.items()):
        _check_allowed(path, allowed_roots)
        if read_text(path) == content:
            result.unchanged.append(path)
        else:
            result.write[path] = content
    for path in sorted(previously_owned - set(desired)):
        if not _is_under(path, allowed_roots):
            continue  # a stale state entry outside what we manage now: leave it alone
        if path.exists():
            result.remove.append(path)
    return result


def _is_under(path: Path, roots: list[Path]) -> bool:
    return any(path == r or r in path.parents for r in roots)


def _check_allowed(path: Path, roots: list[Path]) -> None:
    if ".." in path.parts or not _is_under(path, roots):
        raise ValueError(f"refusing to write {path}: outside the agent's paths")


def _owner_for(path: Path) -> tuple[int, int] | None:
    """Keep an existing file's owner; a new file takes its directory's (so the frontend user can edit
    what lives in its own tree)."""
    for candidate in (path, path.parent):
        try:
            st = candidate.stat()
            return st.st_uid, st.st_gid
        except FileNotFoundError:
            continue
    return None


def write_atomic(path: Path, content: str, mode: int = 0o644) -> None:
    existed = path.exists()
    owner = _owner_for(path)
    if existed:
        mode = path.stat().st_mode & 0o7777
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp, mode)
        if owner is not None and os.geteuid() == 0:
            os.chown(tmp, *owner)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass
        raise


def apply(file_plan: FilePlan) -> None:
    for path, content in sorted(file_plan.write.items()):
        write_atomic(path, content)
    for path in file_plan.remove:
        try:
            path.unlink()
        except FileNotFoundError:
            pass
