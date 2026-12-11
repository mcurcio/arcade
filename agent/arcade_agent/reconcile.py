"""The reconcile loop (docs/architecture.md#boot-and-converge; docs/agent.md#the-reconcile-loop).

Idempotent and safe to interrupt: every step compares what is with what should be and changes only
the difference; files are written atomically; the state that says which files the agent owns is saved
with the union of old and new before anything is written.
"""

from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from arcade_agent import apt, fetch, files, mounts, profile, render, timer
from arcade_agent.paths import FRONTEND_HOME, RETROPIE_CONFIGS, Paths
from arcade_agent.system import (
    Clock, CommandError, InhibitorLock, Runner, Systemd, busy_reason, running_processes, schedule_reboot,
    wait_until_idle,
)

# The frontend's unit, shipped by the platform (docs/agent.md#restarting-the-frontend).
FRONTEND_UNIT = "arcade-frontend.service"
TIMER_UNIT = "arcade-agent.timer"
MAX_ERRORS_LOGGED = 10


@dataclass
class Context:
    paths: Paths
    runner: Runner
    clock: Clock = field(default_factory=Clock)
    list_processes: Callable[[], list[tuple[str, str]]] = running_processes
    max_wait: float = 3600.0
    poll: float = 30.0
    opener: Any = None  # urllib opener for tests; None means urllib.request.urlopen

    @property
    def systemd(self) -> Systemd:
        return Systemd(self.runner)

    @property
    def apt(self) -> apt.Apt:
        return apt.Apt(self.runner, self.paths)


class Frontend:
    """Stops the frontend at most once, and at the end starts it again or restarts it if anything
    changed. EmulationStation writes its settings file when it exits, so it must be stopped before
    that file is edited; it also holds the ROM share open."""

    def __init__(self, systemd: Systemd):
        self.systemd = systemd
        self.stopped = False
        self._exists: bool | None = None

    def exists(self) -> bool:
        if self._exists is None:
            self._exists = self.systemd.exists(FRONTEND_UNIT)
        return self._exists

    def stop(self) -> None:
        if not self.stopped and self.exists() and self.systemd.is_active(FRONTEND_UNIT):
            self.systemd.stop(FRONTEND_UNIT)
            self.stopped = True

    def finish(self, changed: bool) -> str:
        self._exists = None  # the packages just installed may have brought the unit
        if not self.exists():
            return "absent"
        if self.stopped:
            self.systemd.start(FRONTEND_UNIT)
            self.stopped = False
            return "started"
        if changed:
            self.systemd.restart(FRONTEND_UNIT)
            return "restarted"
        return "unchanged"


def load_profile(ctx: Context, result: dict[str, Any]) -> dict[str, Any] | None:
    """The fetched profile if it is valid, else the last good one (with the reason in `errors`)."""
    url = fetch.profile_url(ctx.paths)
    result["profile_url_scheme"] = url.split(":", 1)[0]
    installed = ctx.apt.installed()
    try:
        kwargs = {"opener": ctx.opener} if ctx.opener else {}
        candidate = profile.parse(fetch.fetch(url, ctx.paths, **kwargs))
        candidates = profile.schema_candidates(candidate, installed.get("arcade-defaults"), ctx.paths,
                                               ctx.apt.release_schema)
        origin, errors = profile.check(candidate, candidates)
        result["schema"] = origin
        if not errors:
            result["profile"] = "fetched"
            return candidate
        result["errors"].append(f"profile does not validate against the {origin} schema")
        result["errors"].extend(errors[:MAX_ERRORS_LOGGED])
    except (fetch.FetchError, profile.ProfileError) as error:
        result["errors"].append(f"profile not loaded: {error}")
    last = profile.load_last_good(ctx.paths)
    if last is not None:
        result["profile"] = "last-good"
    return last


def desired_state(prof: dict[str, Any], paths: Paths, state: dict[str, Any]
                  ) -> tuple[dict[Path, str], render.Rendered, dict[Path, str]]:
    """Every file the profile and the installed defaults call for: (all files, the render, mount units)."""
    defaults = render.Defaults.load(paths)
    rendered = render.render(prof, defaults, paths, state.get("emulator_keys", []))
    units = mounts.desired_units(prof, paths)
    window = prof.get("updates", {}).get("window") or (defaults and defaults.window) or timer.FALLBACK_WINDOW
    return {**rendered.files, **units, paths.timer_dropin: timer.dropin_text(window)}, rendered, units


def allowed_roots(paths: Paths) -> list[Path]:
    """The only trees the agent writes or removes rendered files in (docs/agent.md#paths-the-agent-writes)."""
    return [paths.root / RETROPIE_CONFIGS, paths.unit_dir]


def make_frontend_dir(point: Path, paths: Paths) -> None:
    """A mount point, or the local folder used when the profile names no share, owned like the
    frontend user's home so RetroArch can write saves there."""
    home = paths.root / FRONTEND_HOME
    point.mkdir(parents=True)
    if os.geteuid() == 0 and home.exists():
        st = home.stat()
        for folder in [point, *point.parents]:
            if folder == home or home not in folder.parents:
                break
            os.chown(folder, st.st_uid, st.st_gid)


def converge(ctx: Context, prof: dict[str, Any], result: dict[str, Any], frontend: Frontend,
             changed: list[str]) -> None:
    paths, systemd, pkgs = ctx.paths, ctx.systemd, ctx.apt
    tag = prof["release"]
    result["release"] = tag

    # Packages (docs/agent.md#packages).
    source = apt.source_text(tag, paths.on_device(paths.keyring))
    if files.read_text(paths.apt_source) != source:
        files.write_atomic(paths.apt_source, source)
        changed.append(paths.on_device(paths.apt_source))
    pkgs.update()
    package_plan = apt.plan_packages(tag, pkgs.repo_index(tag), pkgs.installed(), prof["systems"])
    if not package_plan.empty:
        frontend.stop()
        asked_before = paths.reboot_required.exists()
        pkgs.execute(package_plan)
        changed.extend(package_plan.describe())
        if not asked_before and paths.reboot_required.exists():
            # Remembered on /run, so a converge that fails after this install still reboots once a
            # later run in the same boot succeeds (docs/agent.md#rebooting-for-a-package).
            files.write_atomic(paths.reboot_pending, "")

    # Settings, mount units and the timer window (docs/agent.md#what-the-agent-renders).
    state = profile.load_state(paths)
    desired, rendered, units = desired_state(prof, paths, state)
    result["warnings"].extend(rendered.warnings)
    owned_before = profile.owned_paths(state, paths)
    file_plan = files.plan(desired, owned_before, allowed_roots(paths))
    owned_after = {p for p in desired if p not in rendered.shared}

    def save(owned: set[Path]) -> None:
        state.update(files=sorted(paths.on_device(p) for p in owned),
                     emulator_keys=rendered.emulator_keys, release=tag)
        profile.save_state(paths, state)

    save(owned_before | owned_after)  # a cut mid-write still knows every file it may have written
    mount_changes = [p for p in file_plan.changed if mounts.is_mount_unit(p, paths)]
    if paths.es_settings in file_plan.write or mount_changes:
        frontend.stop()
    for path in file_plan.remove:
        if mounts.is_mount_unit(path, paths):
            systemd.disable_now(path.name)
    existed = {p for p in file_plan.write if p.exists()}
    files.apply(file_plan)
    save(owned_after)
    changed.extend(paths.on_device(p) for p in file_plan.changed)

    for mount in mounts.MOUNTS:
        point = paths.mount_point(mount)
        if not point.exists():
            make_frontend_dir(point, paths)
            changed.append(paths.on_device(point))
    if any(p.parent == paths.unit_dir or p == paths.timer_dropin for p in file_plan.changed):
        systemd.daemon_reload()
    for unit in sorted(units):
        systemd.enable_now(unit.name)  # also heals a mount that failed at boot (share was down)
        if unit in existed:
            systemd.restart(unit.name)
    if paths.timer_dropin in file_plan.write:
        systemd.restart(TIMER_UNIT)


def run(ctx: Context) -> tuple[int, dict[str, Any]]:
    started = time.monotonic()
    result: dict[str, Any] = {"agent": "arcade-agent", "result": "failed", "errors": [], "warnings": [],
                              "changed": []}

    def finish(status: str, code: int) -> tuple[int, dict[str, Any]]:
        result["result"] = status
        result["seconds"] = round(time.monotonic() - started, 1)
        try:
            files.write_atomic(ctx.paths.state_dir / "last-result.json", json.dumps(result, sort_keys=True) + "\n")
        except OSError:
            pass
        return code, result

    prof = load_profile(ctx, result)
    if prof is None:
        return finish("no-profile", 1)

    reason = wait_until_idle(ctx.list_processes, ctx.clock, ctx.max_wait, ctx.poll)
    if reason is not None:
        result["busy"] = reason
        return finish("busy", 0)

    frontend = Frontend(ctx.systemd)
    try:
        with InhibitorLock(ctx.runner):
            # A game may have started between the idle check and the lock.
            reason = busy_reason(ctx.list_processes())
            if reason is not None:
                result["busy"] = reason
                return finish("busy", 0)
            try:
                converge(ctx, prof, result, frontend, result["changed"])
            finally:
                # Started again even when a step failed, so a failed converge never leaves a dark screen.
                result["frontend"] = frontend.finish(changed=bool(result["changed"]))
    except (CommandError, apt.PlanError, render.DefaultsError, OSError, ValueError) as error:
        result["errors"].append(str(error))
        return finish("failed", 1)

    if result.get("profile") == "fetched":
        profile.save_last_good(ctx.paths, prof)
    reboot(ctx, result)
    status = "applied" if result["changed"] else "unchanged"
    return finish(status, 1 if result["errors"] else 0)


def reboot(ctx: Context, result: dict[str, Any]) -> None:
    """After a converge that succeeded, reboot if a package this agent installed asked for it (the
    ControlBlock's SPI setting works only after one), and only while still idle; a busy cabinet
    reboots after a later converge (docs/agent.md#rebooting-for-a-package)."""
    if not ctx.paths.reboot_pending.exists():
        return
    reason = busy_reason(ctx.list_processes())
    if reason is not None:
        result["reboot"] = f"deferred: {reason}"
        return
    try:
        schedule_reboot(ctx.runner)
    except CommandError as error:
        result["reboot"] = "failed"
        result["errors"].append(str(error))
        return
    result["reboot"] = "scheduled"


def dry_render(prof: dict[str, Any], paths: Paths) -> tuple[files.FilePlan, render.Rendered]:
    """The render half alone, writing nothing: for `render --dry-run`."""
    state = profile.load_state(paths)
    desired, rendered, _ = desired_state(prof, paths, state)
    return files.plan(desired, profile.owned_paths(state, paths), allowed_roots(paths)), rendered
