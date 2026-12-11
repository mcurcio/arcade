"""The systems and their cores, and the names each core goes by in RetroPie and RetroArch.

The system keys and core ids are the profile contract's (schema/profile.schema.json; README.md
#systems). The two name columns are the agent's own facts, kept here only:

- `module` is the RetroPie module id: runcommand's emulator name in emulators.cfg.
- `library` is the core's `library_name` (its .info `corename`): RetroArch names the per-core remap,
  override and shader-preset files after it (docs/agent.md#retroarch-remap-files).
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Core:
    id: str
    system: str
    library: str

    @property
    def package(self) -> str:
        return f"arcade-lr-{self.id}"

    @property
    def module(self) -> str:
        return f"lr-{self.id}"


CORES: tuple[Core, ...] = (
    Core("fbneo", "arcade", "FinalBurn Neo"),
    Core("mame2003-plus", "arcade", "MAME 2003-Plus"),
    Core("fceumm", "nes", "FCEUmm"),
    Core("snes9x", "snes", "Snes9x"),
    Core("genesis-plus-gx", "megadrive", "Genesis Plus GX"),
    Core("gambatte", "gb", "Gambatte"),
    Core("mgba", "gba", "mGBA"),
    Core("pcsx-rearmed", "psx", "PCSX-ReARMed"),
    Core("beetle-pce-fast", "pcengine", "Beetle PCE Fast"),
    Core("stella2014", "atari2600", "Stella 2014"),
    Core("mupen64plus-next", "n64", "Mupen64Plus-Next"),
)

SYSTEMS: tuple[str, ...] = tuple(dict.fromkeys(c.system for c in CORES))
BY_ID = {c.id: c for c in CORES}


def cores_of(system: str) -> list[Core]:
    return [c for c in CORES if c.system == system]


def core_package_names() -> set[str]:
    return {c.package for c in CORES}
