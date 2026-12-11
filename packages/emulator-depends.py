#!/usr/bin/env python3
"""Print the arcade metapackage's Depends on the platform's emulator packages (docs/platform.md#arcade).

Each is pinned to exactly the version emulators/modules.json records for it, computed by the
emulators part's own rule (emulators/tools/pins.py), so the two never disagree.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
PINS = REPO / "emulators" / "tools" / "pins.py"

# The L1 emulator packages the metapackage installs; the cores (arcade-lr-*) stay the profile's choice.
PACKAGES = ("arcade-emulationstation", "arcade-retroarch", "arcade-runcommand")


def load_pins():
    spec = importlib.util.spec_from_file_location("arcade_emulator_pins", PINS)
    assert spec and spec.loader
    pins = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(pins)
    return pins


def depends() -> str:
    pins = load_pins()
    data = pins.load()
    versions = {entry["package"]: pins.package_version(entry) for entry in data["modules"]}
    missing = [p for p in PACKAGES if p not in versions]
    if missing:
        raise SystemExit(f"emulator-depends: emulators/modules.json has no {', '.join(missing)}")
    return ", ".join(f"{p} (= {versions[p]})" for p in PACKAGES)


if __name__ == "__main__":
    sys.stdout.write(depends() + "\n")
