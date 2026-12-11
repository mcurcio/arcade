"""Fakes for the machine: a recording command runner, a fake clock, and a scratch cabinet tree.

No test needs root, systemd, apt or the network (docs/agent.md#tests).
"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from typing import Callable

from arcade_agent.paths import Paths
from arcade_agent.system import Result

REPO = Path(__file__).resolve().parents[2]
URI = "https://github.com/mcurcio/arcade/releases/download/{tag}/"

# A defaults file in the shape docs/agent.md#the-defaults-the-agent-reads describes, with the
# ControlBlock arcade gamepad's buttons in the order RetroArch's udev driver numbers them.
DEFAULTS = {
    "controlblock": {
        "pins": {
            "up": {"retropad": "up", "axis": "-1"},
            "down": {"retropad": "down", "axis": "+1"},
            "left": {"retropad": "left", "axis": "-0"},
            "right": {"retropad": "right", "axis": "+0"},
            "b1": {"retropad": "b", "button": 0},
            "b2": {"retropad": "a", "button": 1},
            "b3": {"retropad": "y", "button": 2},
            "b4": {"retropad": "x", "button": 3},
            "b5": {"retropad": "l", "button": 4},
            "b6": {"retropad": "r", "button": 5},
            "b7": {"retropad": "l2", "button": 6},
            "b8": {"retropad": "r2", "button": 7},
            "coin": {"retropad": "select", "button": 10},
            "start": {"retropad": "start", "button": 11},
        },
        "players": {"cb1.p1": 1, "cb1.p2": 2},
    },
    "wiring": {
        f"cb1.{p}.{pin}": f"{p}.{pin}"
        for p in ("p1", "p2")
        for pin in ("up", "down", "left", "right", "b1", "b2", "b3", "b4", "b5", "b6", "b7", "b8", "start", "coin")
    },
    "hotkeys": {"enable": "p1.coin", "exit": "p1.start", "menu": "p1.b1"},
    "layouts": {s: "pad" for s in ("arcade", "nes", "snes", "megadrive", "gb", "gba", "psx", "pcengine",
                                   "atari2600", "n64")},
    "shaders": {"arcade": "crt-pi"},
    "theme": "carbon-2021",
    "updates": {"window": "02:00-04:00"},
}
PAD_LAYOUT = {"buttons": {"b": "p1.b1", "a": "p1.b2", "y": "p1.b3", "x": "p1.b4", "l": "p1.b5", "r": "p1.b6",
                          "select": "p1.coin", "start": "p1.start"}}
SIX_LAYOUT = {"buttons": {"y": "p1.b1", "x": "p1.b2", "l": "p1.b3", "b": "p1.b4", "a": "p1.b5", "r": "p1.b6",
                          "select": "p1.coin", "start": "p1.start"}}


def example_profile() -> dict:
    return json.loads((REPO / "examples" / "profile.example.json").read_text())


def packages_index(versions: dict[str, str]) -> str:
    return "\n".join(f"Package: {n}\nVersion: {v}\nArchitecture: all\n" for n, v in versions.items())


def strip_options(argv: list[str]) -> list[str]:
    """argv without apt's `-o Name=value` pairs, so rules match on the command itself."""
    out, skip = [], False
    for arg in argv:
        if skip:
            skip = False
        elif arg == "-o":
            skip = True
        else:
            out.append(arg)
    return out


class FakeHandle:
    def __init__(self, log: list[str], argv: list[str]):
        self.log = log
        self.argv = argv
        log.append("spawn " + " ".join(argv))

    def stop(self) -> None:
        self.log.append("stop " + self.argv[0])


class FakeRunner:
    """Records every command; answers from `rules`: (prefix, Result or callable(argv) -> Result)."""

    def __init__(self) -> None:
        self.calls: list[list[str]] = []
        self.log: list[str] = []
        self.rules: list[tuple[list[str], Result | Callable[[list[str], str | None], Result]]] = []

    def on(self, prefix: list[str], answer) -> None:
        self.rules.insert(0, (prefix, answer))

    def run(self, argv, *, env=None, cwd=None, check=True):
        from arcade_agent.system import CommandError

        self.calls.append(list(argv))
        self.log.append(" ".join(argv))
        result = Result(0)
        bare = strip_options(argv)
        for prefix, answer in self.rules:
            if bare[:len(prefix)] == prefix:
                result = answer(argv, cwd) if callable(answer) else answer
                break
        if check and result.returncode != 0:
            raise CommandError(list(argv), result)
        return result

    def spawn(self, argv):
        return FakeHandle(self.log, list(argv))

    def commands(self, first: str) -> list[list[str]]:
        return [c for c in self.calls if c and c[0] == first]


class FakeClock:
    def __init__(self) -> None:
        self.t = 0.0
        self.sleeps: list[float] = []

    def now(self) -> float:
        return self.t

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.t += seconds


class CabinetTest(unittest.TestCase):
    """A scratch cabinet: / is a temporary directory holding the release defaults and a profile."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.paths = Paths(self.root)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def write(self, rel: str, content: str | dict) -> Path:
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content if isinstance(content, str) else json.dumps(content))
        return path

    def install_defaults(self, schema: bool = True) -> None:
        self.write("usr/share/arcade/defaults.json", DEFAULTS)
        self.write("usr/share/arcade/layouts/pad.json", PAD_LAYOUT)
        self.write("usr/share/arcade/layouts/six-button.json", SIX_LAYOUT)
        self.write("usr/share/arcade/shaders/crt-pi.glslp", "shaders = 1\n")
        if schema:
            self.write("usr/share/arcade/profile.schema.json", (REPO / "schema" / "profile.schema.json").read_text())
        (self.root / "home/arcade").mkdir(parents=True, exist_ok=True)

    def read(self, rel: str) -> str:
        return (self.root / rel).read_text()
