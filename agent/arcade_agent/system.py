"""The thin layer that touches the machine: commands, systemd, processes, the inhibitor lock.

Everything above this module is computed as plans from data; tests replace `Runner` with a fake that
records commands and scripts their results, so no test needs root, systemd or the network.
"""

from __future__ import annotations

import os
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Protocol


@dataclass
class Result:
    returncode: int
    stdout: str = ""
    stderr: str = ""


class CommandError(Exception):
    def __init__(self, argv: list[str], result: Result):
        tail = (result.stderr or result.stdout).strip().splitlines()[-3:]
        super().__init__(f"{' '.join(argv)} exited {result.returncode}: {' | '.join(tail)}")
        self.argv = argv
        self.result = result


class Handle(Protocol):
    def stop(self) -> None: ...


class Runner(Protocol):
    def run(self, argv: list[str], *, env: dict[str, str] | None = None, cwd: str | None = None,
            check: bool = True) -> Result: ...

    def spawn(self, argv: list[str]) -> Handle: ...


class _Process:
    def __init__(self, popen: subprocess.Popen[bytes]):
        self.popen = popen

    def stop(self) -> None:
        if self.popen.poll() is None:
            self.popen.terminate()
            try:
                self.popen.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.popen.kill()
                self.popen.wait()


class SubprocessRunner:
    def run(self, argv: list[str], *, env: dict[str, str] | None = None, cwd: str | None = None,
            check: bool = True) -> Result:
        full_env = dict(os.environ, **(env or {}))
        proc = subprocess.run(argv, env=full_env, cwd=cwd, capture_output=True, text=True, check=False)
        result = Result(proc.returncode, proc.stdout, proc.stderr)
        if check and proc.returncode != 0:
            raise CommandError(argv, result)
        return result

    def spawn(self, argv: list[str]) -> Handle:
        return _Process(subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                         stderr=subprocess.DEVNULL))


@dataclass
class Systemd:
    runner: Runner
    actions: list[str] = field(default_factory=list)

    def _ctl(self, *args: str, check: bool = True) -> Result:
        self.actions.append("systemctl " + " ".join(args))
        return self.runner.run(["systemctl", *args], check=check)

    def daemon_reload(self) -> None:
        self._ctl("daemon-reload")

    def exists(self, unit: str) -> bool:
        out = self._ctl("show", "--property=LoadState", "--value", unit, check=False)
        return out.returncode == 0 and out.stdout.strip() == "loaded"

    def is_active(self, unit: str) -> bool:
        return self._ctl("is-active", "--quiet", unit, check=False).returncode == 0

    def enable_now(self, unit: str) -> None:
        self._ctl("enable", "--now", unit)

    def disable_now(self, unit: str) -> None:
        self._ctl("disable", "--now", unit, check=False)

    def restart(self, unit: str) -> None:
        self._ctl("restart", unit)

    def start(self, unit: str) -> None:
        self._ctl("start", unit)

    def stop(self, unit: str) -> None:
        self._ctl("stop", unit)


# --- Rebooting for a package (docs/agent.md#rebooting-for-a-package) ---

# Scheduled through logind (systemd 254 and later) a minute ahead, so the agent logs its result and
# exits before the reboot stops its unit.
REBOOT = ["systemctl", "reboot", "--when=+1min"]


def schedule_reboot(runner: Runner) -> None:
    runner.run(REBOOT)


# --- Idle detection (docs/agent.md#waiting-for-idle) ---

# A game runs through runcommand, which starts RetroArch; either one running means "not idle".
BUSY_COMMS = {"retroarch", "runcommand.sh"}
BUSY_ARGS = ("runcommand.sh",)


def running_processes(proc: Path = Path("/proc")) -> list[tuple[str, str]]:
    """(comm, cmdline) of every process we can read; processes that vanish mid-scan are skipped."""
    found: list[tuple[str, str]] = []
    try:
        entries = list(proc.iterdir())
    except OSError:
        return found
    for entry in entries:
        if not entry.name.isdigit():
            continue
        try:
            comm = (entry / "comm").read_text(errors="replace").strip()
            cmdline = (entry / "cmdline").read_bytes().replace(b"\0", b" ").decode(errors="replace").strip()
        except OSError:
            continue
        found.append((comm, cmdline))
    return found


def busy_reason(processes: list[tuple[str, str]]) -> str | None:
    for comm, cmdline in processes:
        if comm in BUSY_COMMS or any(marker in cmdline for marker in BUSY_ARGS):
            return f"{comm or cmdline.split(' ')[0]} is running"
    return None


@dataclass
class Clock:
    now: Callable[[], float] = time.monotonic
    sleep: Callable[[float], None] = time.sleep


def wait_until_idle(list_processes: Callable[[], list[tuple[str, str]]], clock: Clock,
                    max_wait: float, poll: float = 30.0) -> str | None:
    """None once nothing is running; else the last busy reason after `max_wait` seconds."""
    deadline = clock.now() + max_wait
    while True:
        reason = busy_reason(list_processes())
        if reason is None:
            return None
        if clock.now() >= deadline:
            return reason
        clock.sleep(min(poll, max(0.0, deadline - clock.now())) or poll)


# --- The shutdown inhibitor (docs/agent.md#the-inhibitor-lock) ---

INHIBIT = [
    "systemd-inhibit", "--what=shutdown:sleep", "--who=arcade-agent",
    "--why=Installing updates and applying the profile", "--mode=block",
    "sleep", "infinity",
]


class InhibitorLock:
    """Holds a blocking shutdown inhibitor while the `with` body runs.

    systemd-inhibit holds the lock for as long as its child lives, so the lock is a `sleep infinity`
    child that we stop on exit; if the agent dies, the child's lock goes with the child's parent
    service cgroup when systemd stops the oneshot.
    """

    def __init__(self, runner: Runner):
        self.runner = runner
        self.handle: Handle | None = None

    def __enter__(self) -> "InhibitorLock":
        self.handle = self.runner.spawn(INHIBIT)
        return self

    def __exit__(self, *exc: object) -> None:
        if self.handle is not None:
            self.handle.stop()
            self.handle = None
