"""Render the release's defaults, then the profile, into the files RetroArch, runcommand and
EmulationStation read. Pure: data in, `{path: content}` out; nothing here touches the disk except
reading the defaults and the two shared files it edits a line of.

The formats and why each file is where it is: docs/agent.md#what-the-agent-renders.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from arcade_agent import files, systems
from arcade_agent.paths import Paths

# RetroArch's RetroPad button ids (libretro.h RETRO_DEVICE_ID_JOYPAD_*), which a remap file's values
# are, keyed by the names RetroArch uses in remap keys (configuration.c, input_remapping_load_file).
RETROPAD_IDS = {
    "b": 0, "y": 1, "select": 2, "start": 3, "up": 4, "down": 5, "left": 6, "right": 7,
    "a": 8, "x": 9, "l": 10, "r": 11, "l2": 12, "r2": 13, "l3": 14, "r3": 15,
}
RETROPAD_ORDER = list(RETROPAD_IDS)
UNMAPPED = -1  # a remap value of -1 is RARCH_UNMAPPED: the input does nothing in the core

# Profile hotkey name -> RetroArch bind name (configuration.c, DECLARE_META_BIND).
HOTKEYS = {
    "enable": "enable_hotkey", "exit": "exit_emulator", "menu": "menu_toggle", "reset": "reset",
    "pause": "pause_toggle", "save-state": "save_state", "load-state": "load_state",
    "state-slot-next": "state_slot_increase", "state-slot-prev": "state_slot_decrease",
    "fast-forward": "toggle_fast_forward", "screenshot": "screenshot",
}

# A layout always covers the stick unless it says otherwise.
IMPLICIT_DIRECTIONS = {d: f"p1.{d}" for d in ("up", "down", "left", "right")}
DEFAULT_PLAYERS = {"cb1.p1": 1, "cb1.p2": 2, "cb2.p1": 3, "cb2.p2": 4}
SHADER_EXTENSIONS = ("glslp", "slangp")
HEADER = "# Written by arcade-agent from the release's defaults and the profile; edits are overwritten.\n"


class DefaultsError(Exception):
    pass


@dataclass
class Defaults:
    pins: dict[str, dict[str, Any]]
    players: dict[str, int]
    wiring: dict[str, str]
    hotkeys: dict[str, str]
    layouts: dict[str, str]
    shaders: dict[str, str]
    theme: str | None
    window: str | None

    @classmethod
    def load(cls, paths: Paths) -> "Defaults | None":
        text = files.read_text(paths.defaults_file)
        if text is None:
            return None
        try:
            raw = json.loads(text)
            cb = raw.get("controlblock", {})
            return cls(
                pins=dict(cb.get("pins", {})),
                players=dict(cb.get("players", DEFAULT_PLAYERS)),
                wiring=dict(raw.get("wiring", {})),
                hotkeys=dict(raw.get("hotkeys", {})),
                layouts=dict(raw.get("layouts", {})),
                shaders=dict(raw.get("shaders", {})),
                theme=raw.get("theme"),
                window=raw.get("updates", {}).get("window"),
            )
        except (json.JSONDecodeError, AttributeError, TypeError, ValueError) as error:
            raise DefaultsError(f"{paths.defaults_file}: {error}") from None


@dataclass
class Rendered:
    files: dict[Path, str] = field(default_factory=dict)
    shared: set[Path] = field(default_factory=set)  # files others also write; never removed by us
    emulator_keys: list[str] = field(default_factory=list)
    frontend_settings_changed: bool = False
    warnings: list[str] = field(default_factory=list)


def clean_name(name: str) -> str:
    """runcommand's clean_name(): / becomes _, then anything but [a-zA-Z0-9_-] is dropped."""
    return re.sub(r"[^a-zA-Z0-9_\-]", "", name.replace("/", "_"))


def _player(position: str) -> tuple[int, str]:
    player, control = position.split(".", 1)
    return int(player[1:]), control


def _input_parts(name: str) -> tuple[str, str]:
    board, connector, pin = name.split(".")
    return f"{board}.{connector}", pin


class Renderer:
    def __init__(self, profile: dict[str, Any], defaults: Defaults | None, paths: Paths):
        self.profile = profile
        self.defaults = defaults
        self.paths = paths
        self.out = Rendered()
        controls = profile.get("controls", {})
        self.system_maps: dict[str, dict[str, Any]] = controls.get("systems", {})
        self.games: dict[str, dict[str, Any]] = controls.get("games", {})
        self.systems: list[str] = [s for s in profile.get("systems", []) if s in systems.SYSTEMS]
        self._layout_cache: dict[str, dict[str, str] | None] = {}
        if defaults is not None:
            self.wiring = {**defaults.wiring, **controls.get("wiring", {})}
            self.hotkeys = {**defaults.hotkeys, **controls.get("hotkeys", {})}

    def warn(self, message: str) -> None:
        if message not in self.out.warnings:
            self.out.warnings.append(message)

    # --- Layouts and button maps (docs/profile.md#button-maps) ---

    def layout(self, name: str) -> dict[str, str] | None:
        if name not in self._layout_cache:
            text = files.read_text(self.paths.layout_file(name))
            buttons = None
            if text is None:
                self.warn(f"layout {name!r} is not in this release's defaults")
            else:
                try:
                    raw = json.loads(text)
                    buttons = {k: v for k, v in raw["buttons"].items() if k in RETROPAD_IDS}
                except (json.JSONDecodeError, KeyError, TypeError, AttributeError):
                    self.warn(f"layout {name!r} is not a {{\"buttons\": {{...}}}} object")
            self._layout_cache[name] = buttons
        return self._layout_cache[name]

    def _levels(self, system: str, game: dict[str, Any] | None) -> list[dict[str, str]]:
        """The button maps that apply, least specific first."""
        assert self.defaults is not None
        sys_map = self.system_maps.get(system, {})
        levels: list[dict[str, str]] = [dict(IMPLICIT_DIRECTIONS)]
        if game and "layout" in game:
            levels.append(self.layout(game["layout"]) or {})
        else:
            name = sys_map.get("layout") or self.defaults.layouts.get(system)
            if name:
                levels.append(self.layout(name) or {})
            levels.append({k: v for k, v in sys_map.items() if k in RETROPAD_IDS})
        if game:
            levels.append({k: v for k, v in game.items() if k in RETROPAD_IDS})
        return levels

    def position_to_key(self, system: str, game: dict[str, Any] | None, label: str) -> dict[str, str]:
        """Player-1 control (b1, start, up, ...) -> the RetroPad button it drives."""
        key_pos: dict[str, tuple[str, int]] = {}
        for level, mapping in enumerate(self._levels(system, game)):
            for key in RETROPAD_ORDER:
                if key in mapping:
                    key_pos[key] = (mapping[key], level)
        result: dict[str, tuple[str, int]] = {}
        for key, (pos, level) in sorted(key_pos.items(), key=lambda kv: (kv[1][1], RETROPAD_IDS[kv[0]])):
            control = _player(pos)[1]
            if control in result and result[control][1] == level:
                self.warn(f"{label}: {pos} drives both {result[control][0]} and {key}; {key} wins")
            result[control] = (key, level)
        return {control: key for control, (key, _) in result.items()}

    # --- Remap files (docs/agent.md#retroarch-remap-files) ---

    def remap(self, system: str, game: dict[str, Any] | None, label: str) -> str:
        assert self.defaults is not None
        controls = self.position_to_key(system, game, label)
        lines = [HEADER]
        for port in (1, 2):
            entries: dict[str, int] = {}
            for input_name in sorted(self.wiring):
                connector, pin = _input_parts(input_name)
                if self.defaults.players.get(connector) != port:
                    continue
                source = self.defaults.pins.get(pin, {}).get("retropad")
                if source not in RETROPAD_IDS:
                    continue
                player, control = _player(self.wiring[input_name])
                if player != port:
                    self.warn(f"{input_name} is wired to {self.wiring[input_name]}, another player's "
                              "gamepad: a remap cannot cross gamepads, so it is left unmapped")
                    entries[source] = UNMAPPED
                    continue
                key = controls.get(control)
                entries[source] = RETROPAD_IDS[key] if key else UNMAPPED
            for source in RETROPAD_ORDER:
                if source in entries:
                    lines.append(f'input_player{port}_btn_{source} = "{entries[source]}"\n')
        return "".join(lines)

    def render_remaps(self) -> None:
        for system in self.systems:
            for core in systems.cores_of(system):
                folder = self.paths.system_config_dir(system) / core.library
                self.out.files[folder / f"{core.library}.rmp"] = self.remap(system, None, system)
        for key, game in sorted(self.games.items()):
            system, stem = key.split("/", 1)
            if system not in self.systems:
                continue
            if not any(k == "layout" or k in RETROPAD_IDS for k in game):
                continue  # only a core: nothing to remap
            cores = [systems.BY_ID[game["core"]]] if "core" in game else systems.cores_of(system)
            for core in cores:
                folder = self.paths.system_config_dir(system) / core.library
                self.out.files[folder / f"{stem}.rmp"] = self.remap(system, game, key)

    # --- Hotkeys and shaders, per core (docs/agent.md#hotkeys-and-shaders) ---

    def hotkey_lines(self) -> str:
        assert self.defaults is not None
        lines = []
        for name, bind in HOTKEYS.items():
            position = self.hotkeys.get(name)
            if not position:
                continue
            player, _ = _player(position)
            inputs = [i for i, p in sorted(self.wiring.items())
                      if p == position and self.defaults.players.get(_input_parts(i)[0]) == 1]
            if player != 1 or not inputs:
                self.warn(f"hotkey {name} = {position}: hotkeys read player 1's gamepad; no player 1 input "
                          "is wired there, so it is left out")
                continue
            pin = self.defaults.pins.get(_input_parts(inputs[0])[1], {})
            if "button" in pin:
                lines.append(f'input_{bind}_btn = "{pin["button"]}"\n')
            elif "axis" in pin:
                lines.append(f'input_{bind}_axis = "{pin["axis"]}"\n')
            else:
                self.warn(f"hotkey {name}: the defaults give no button or axis for {inputs[0]}")
        return "".join(lines)

    def render_overrides_and_shaders(self) -> None:
        assert self.defaults is not None
        hotkeys = self.hotkey_lines()
        shaders = {**self.defaults.shaders, **self.profile.get("video", {}).get("shader", {})}
        for system in self.systems:
            preset = self.shader_reference(shaders.get(system))
            for core in systems.cores_of(system):
                folder = self.paths.retroarch_menu_config_dir / core.library
                self.out.files[folder / f"{core.library}.cfg"] = HEADER + hotkeys
                if preset is not None:
                    ext, text = preset
                    self.out.files[folder / f"{core.library}.{ext}"] = text

    def shader_reference(self, name: str | None) -> tuple[str, str] | None:
        if not name or name == "none":
            return None
        for ext in SHADER_EXTENSIONS:
            path = self.paths.shader_preset(name, ext)
            if path.exists():
                return ext, f'{HEADER}#reference "{self.paths.on_device(path)}"\n'
        self.warn(f"shader {name!r} is not in this release's defaults")
        return None

    # --- runcommand's per-ROM emulator (docs/agent.md#runcommand-per-rom-emulators) ---

    def render_emulators(self, previously_owned: list[str]) -> None:
        desired: dict[str, str] = {}
        for key, game in sorted(self.games.items()):
            system, stem = key.split("/", 1)
            if "core" not in game or system not in self.systems:
                continue
            ini_key = clean_name(f"{system}_{stem}")
            if ini_key in desired:
                self.warn(f"{key}: runcommand's key {ini_key} is also another game's")
            desired[ini_key] = systems.BY_ID[game["core"]].module
        path = self.paths.emulators_cfg
        current = files.read_text(path)
        stale = set(previously_owned) - set(desired)
        if current is None and not desired:
            self.out.emulator_keys = []
            return
        text = edit_ini(current or "", desired, stale)
        self.out.files[path] = text
        self.out.shared.add(path)
        self.out.emulator_keys = sorted(desired)

    # --- EmulationStation's theme (docs/agent.md#the-theme) ---

    def render_theme(self) -> None:
        assert self.defaults is not None
        theme = self.profile.get("frontend", {}).get("theme") or self.defaults.theme
        if not theme:
            return
        path = self.paths.es_settings
        current = files.read_text(path)
        text = set_es_string(current, "ThemeSet", theme)
        if text != current:
            self.out.frontend_settings_changed = True
        self.out.files[path] = text
        self.out.shared.add(path)

    def render(self, previously_owned_keys: list[str]) -> Rendered:
        self.render_emulators(previously_owned_keys)
        if self.defaults is None:
            self.warn("no release defaults installed (/usr/share/arcade/defaults.json): controls, "
                      "shaders and theme are not rendered")
            return self.out
        self.render_remaps()
        self.render_overrides_and_shaders()
        self.render_theme()
        return self.out


def edit_ini(text: str, desired: dict[str, str], stale: set[str]) -> str:
    """Set `key = "value"` lines as runcommand's iniSet writes them; drop the stale keys; keep every
    other line (runcommand's own choices) as it is."""
    out: list[str] = []
    done: set[str] = set()
    pattern = re.compile(r"^\s*([^\s=]+)\s*=")
    for line in text.splitlines(keepends=True):
        m = pattern.match(line)
        key = m.group(1) if m else None
        if key in desired:
            if key not in done:
                out.append(f'{key} = "{desired[key]}"\n')
                done.add(key)
            continue
        if key in stale:
            continue
        out.append(line if line.endswith("\n") else line + "\n")
    for key in sorted(desired):
        if key not in done:
            out.append(f'{key} = "{desired[key]}"\n')
    return "".join(out)


def _xml_attr(value: str) -> str:
    return value.replace("&", "&amp;").replace('"', "&quot;").replace("<", "&lt;").replace(">", "&gt;")


def set_es_string(text: str | None, name: str, value: str) -> str:
    """Set one `<string name=... value=... />` line of es_settings.cfg, leaving every other line."""
    line = f'<string name="{name}" value="{_xml_attr(value)}" />\n'
    if not text:
        return '<?xml version="1.0"?>\n' + line
    pattern = re.compile(r'^\s*<string\s+name="' + re.escape(name) + r'"\s+value="[^"]*"\s*/>\s*$')
    lines = text.splitlines(keepends=True)
    for i, existing in enumerate(lines):
        if pattern.match(existing):
            lines[i] = line
            return "".join(lines)
    if lines and not lines[-1].endswith("\n"):
        lines[-1] += "\n"
    return "".join(lines) + line


def render(profile: dict[str, Any], defaults: Defaults | None, paths: Paths,
           previously_owned_keys: list[str]) -> Rendered:
    return Renderer(profile, defaults, paths).render(previously_owned_keys)
