"""Every path the agent reads or writes on the cabinet, in one place.

All paths hang off `root` so tests (and `render --dry-run --root`) run against a scratch tree with
no root rights. docs/agent.md#paths-the-agent-writes lists them with the reason for each.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

# The RetroPie layout the frontend and RetroArch use (docs/agent.md#paths-the-agent-writes).
RETROPIE_CONFIGS = "opt/retropie/configs"
FRONTEND_USER = "arcade"
FRONTEND_HOME = "home/arcade"


@dataclass(frozen=True)
class Paths:
    root: Path = Path("/")

    def _p(self, rel: str) -> Path:
        return self.root / rel

    # Inputs.
    @property
    def arcade_conf(self) -> Path:
        return self._p("boot/firmware/arcade.conf")

    @property
    def defaults_dir(self) -> Path:
        return self._p("usr/share/arcade")

    @property
    def installed_schema(self) -> Path:
        return self.defaults_dir / "profile.schema.json"

    @property
    def defaults_file(self) -> Path:
        return self.defaults_dir / "defaults.json"

    def layout_file(self, name: str) -> Path:
        return self.defaults_dir / "layouts" / f"{name}.json"

    def shader_preset(self, name: str, ext: str) -> Path:
        return self.defaults_dir / "shaders" / f"{name}.{ext}"

    @property
    def keyring(self) -> Path:
        return self._p("usr/share/keyrings/arcade-archive-keyring.gpg")

    # The agent's own state.
    @property
    def state_dir(self) -> Path:
        return self._p("var/lib/arcade-agent")

    @property
    def last_good(self) -> Path:
        return self.state_dir / "profile.json"

    @property
    def state_file(self) -> Path:
        return self.state_dir / "state.json"

    # A reboot a package asked for (docs/agent.md#rebooting-for-a-package). Both on /run, which a
    # reboot empties.
    @property
    def reboot_required(self) -> Path:
        return self._p("run/reboot-required")

    @property
    def reboot_pending(self) -> Path:
        return self._p("run/arcade-agent/reboot-pending")

    # apt.
    @property
    def apt_source(self) -> Path:
        return self._p("etc/apt/sources.list.d/arcade.sources")

    # systemd.
    @property
    def unit_dir(self) -> Path:
        return self._p("etc/systemd/system")

    @property
    def timer_dropin(self) -> Path:
        return self.unit_dir / "arcade-agent.timer.d" / "window.conf"

    # RetroArch and runcommand (RetroPie layout).
    def system_config_dir(self, system: str) -> Path:
        return self._p(f"{RETROPIE_CONFIGS}/{system}")

    @property
    def emulators_cfg(self) -> Path:
        return self._p(f"{RETROPIE_CONFIGS}/all/emulators.cfg")

    @property
    def retroarch_menu_config_dir(self) -> Path:
        return self._p(f"{RETROPIE_CONFIGS}/all/retroarch/config")

    # EmulationStation.
    @property
    def es_settings(self) -> Path:
        return self._p(f"{RETROPIE_CONFIGS}/all/emulationstation/es_settings.cfg")

    # The frontend user's RetroPie tree (docs/profile.md#paths-on-the-cabinet).
    def mount_point(self, mount: str) -> Path:
        folder = {"roms": "roms", "bios": "BIOS", "saves": "saves", "media": "media"}[mount]
        return self._p(f"{FRONTEND_HOME}/RetroPie/{folder}")

    def on_device(self, path: Path) -> str:
        """The path as the cabinet sees it (for unit files and log lines)."""
        return "/" + str(path.relative_to(self.root)).lstrip("/")
