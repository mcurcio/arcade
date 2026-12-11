#!/usr/bin/python3 -I
"""Build arcade-defaults' tree, /usr/share/arcade/, from defaults.json and the files beside it.

    python3 -I generate.py SCHEMA DESTDIR

defaults.json is the one home of the ControlBlock facts (its gamepad's buttons, the RetroPad bind
each pin gets, the default wiring and hotkeys); the RetroArch joypad autoconfig, the RetroArch base
config's hotkeys and EmulationStation's input config are derived from it here, so they cannot
disagree. docs/platform.md#arcade-defaults says what each file is for. Standard library only.
"""

from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path
from xml.sax.saxutils import quoteattr

HERE = Path(__file__).resolve().parent
SHARE = Path("usr/share/arcade")
CONTROLS = ("up", "down", "left", "right", "b1", "b2", "b3", "b4", "b5", "b6", "b7", "b8", "start", "coin")
RETROPAD = ("b", "y", "select", "start", "up", "down", "left", "right", "a", "x", "l", "r", "l2", "r2", "l3", "r3")

# The arcade gamepad's keys, in evdev code order (linux/input-event-codes.h). RetroArch's udev joypad
# driver and SDL's Linux joystick driver both number a device's buttons by walking its key codes
# upward from BTN_JOYSTICK (0x120), so the button number of a key is its index in this list
# (docs/platform.md#how-the-gamepad-is-numbered).
EVDEV_KEYS = {
    "BTN_A": 0x130, "BTN_B": 0x131, "BTN_C": 0x132, "BTN_X": 0x133, "BTN_Y": 0x134, "BTN_Z": 0x135,
    "BTN_TL": 0x136, "BTN_TR": 0x137, "BTN_TL2": 0x138, "BTN_TR2": 0x139, "BTN_SELECT": 0x13A,
    "BTN_START": 0x13B,
}
# ABS_X then ABS_Y are the device's only axes, so they are axis 0 and axis 1.
EVDEV_AXES = {"ABS_X": 0, "ABS_Y": 1}

# Profile hotkey name -> RetroArch bind name (configuration.c, DECLARE_META_BIND), as the agent uses.
HOTKEY_BINDS = {
    "enable": "enable_hotkey", "exit": "exit_emulator", "menu": "menu_toggle", "reset": "reset",
    "pause": "pause_toggle", "save-state": "save_state", "load-state": "load_state",
    "state-slot-next": "state_slot_increase", "state-slot-prev": "state_slot_decrease",
    "fast-forward": "toggle_fast_forward", "screenshot": "screenshot",
}

# RetroPad bind -> EmulationStation's input name (GuiInputConfig.cpp's list, lower-cased as
# InputConfig stores names).
ES_NAMES = {
    "up": "up", "down": "down", "left": "left", "right": "right", "a": "a", "b": "b", "x": "x",
    "y": "y", "l": "leftshoulder", "r": "rightshoulder", "l2": "lefttrigger", "r2": "righttrigger",
    "l3": "leftthumb", "r3": "rightthumb", "select": "select", "start": "start",
}

# A keyboard fallback for whoever plugs one in to service the cabinet (SDL keycodes).
ES_KEYBOARD = {
    "up": 1073741906, "down": 1073741905, "left": 1073741904, "right": 1073741903,
    "a": 13, "b": 8, "start": 32, "select": 9,
}


class DefaultsError(ValueError):
    pass


def load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def device_button(evdev: str) -> int:
    """The button number RetroArch and SDL give a key of the arcade gamepad."""
    return sorted(EVDEV_KEYS.values()).index(EVDEV_KEYS[evdev])


def device_axis(evdev: str) -> str:
    """RetroArch's axis string for a stick direction such as ABS_Y-: sign, then axis number."""
    return f"{evdev[-1]}{EVDEV_AXES[evdev[:-1]]}"


def check(defaults: dict) -> None:
    """Refuse defaults whose derived files would be wrong; each fact is checked against the gamepad."""
    pins = defaults["controlblock"]["pins"]
    if sorted(pins) != sorted(CONTROLS):
        raise DefaultsError(f"pins must name exactly {', '.join(CONTROLS)}")
    binds = [pin["retropad"] for pin in pins.values()]
    if len(set(binds)) != len(binds) or not set(binds) <= set(RETROPAD):
        raise DefaultsError("each pin needs its own RetroPad bind")
    for name, pin in pins.items():
        evdev = pin["evdev"]
        if evdev in EVDEV_KEYS:
            if pin.get("button") != device_button(evdev):
                raise DefaultsError(f"pin {name}: {evdev} is button {device_button(evdev)}")
        elif evdev[:-1] in EVDEV_AXES and evdev[-1] in "+-":
            if pin.get("axis") != device_axis(evdev):
                raise DefaultsError(f"pin {name}: {evdev} is axis {device_axis(evdev)}")
        else:
            raise DefaultsError(f"pin {name}: unknown evdev input {evdev}")


def hotkey_pin(defaults: dict, position: str) -> dict | None:
    """The pin of player 1's gamepad that the default wiring puts at a panel position."""
    players = defaults["controlblock"]["players"]
    for input_name, wired in sorted(defaults["wiring"].items()):
        board, connector, pin = input_name.split(".")
        if wired == position and players.get(f"{board}.{connector}") == 1:
            return defaults["controlblock"]["pins"][pin]
    return None


def bind_line(bind: str, pin: dict) -> str:
    if "button" in pin:
        return f'input_{bind}_btn = "{pin["button"]}"\n'
    return f'input_{bind}_axis = "{pin["axis"]}"\n'


def retroarch_autoconfig(defaults: dict) -> str:
    """RetroArch's joypad autoconfig for the ControlBlock gamepad (one file serves both pads)."""
    device = defaults["controlblock"]["device"]
    lines = [
        "# The ControlBlock arcade gamepad, as arcade's defaults bind it (generated from defaults.json).\n",
        f'input_device = "{device["name"]}"\n',
        'input_driver = "udev"\n',
        f'input_vendor_id = "{device["vendor"]}"\n',
        f'input_product_id = "{device["product"]}"\n',
    ]
    pins = defaults["controlblock"]["pins"]
    for control in CONTROLS:
        lines.append(bind_line(pins[control]["retropad"], pins[control]))
    return "".join(lines)


def retroarch_config(defaults: dict, template: str) -> str:
    """The base RetroArch settings, then the default hotkeys on player 1's gamepad."""
    lines = [template, "\n# Hotkeys (defaults.json's hotkeys through its wiring; per core the agent overrides them).\n"]
    for name, position in defaults["hotkeys"].items():
        pin = hotkey_pin(defaults, position)
        if pin is None:
            raise DefaultsError(f"hotkey {name}: no player-1 input is wired to {position}")
        lines.append(bind_line(HOTKEY_BINDS[name], pin))
    return "".join(lines)


def es_input(defaults: dict) -> str:
    """EmulationStation's input config: the ControlBlock gamepad (matched by name) and a keyboard."""
    device = defaults["controlblock"]["device"]
    pins = defaults["controlblock"]["pins"]
    out = ['<?xml version="1.0"?>\n<inputList>\n',
           f'\t<inputConfig type="joystick" deviceName={quoteattr(device["name"])}>\n']
    entries = [(ES_NAMES[pins[c]["retropad"]], pins[c]) for c in CONTROLS]
    enable = hotkey_pin(defaults, defaults["hotkeys"]["enable"]) if "enable" in defaults["hotkeys"] else None
    if enable is not None:
        entries.append(("hotkeyenable", enable))
    for name, pin in entries:
        if "button" in pin:
            out.append(f'\t\t<input name="{name}" type="button" id="{pin["button"]}" value="1" />\n')
        else:
            sign, axis = pin["axis"][0], pin["axis"][1:]
            out.append(f'\t\t<input name="{name}" type="axis" id="{axis}" value="{-1 if sign == "-" else 1}" />\n')
    out.append("\t</inputConfig>\n")
    out.append('\t<inputConfig type="keyboard" deviceName="Keyboard" deviceGUID="-1">\n')
    for name, key in ES_KEYBOARD.items():
        out.append(f'\t\t<input name="{name}" type="key" id="{key}" value="1" />\n')
    out.append("\t</inputConfig>\n</inputList>\n")
    return "".join(out)


def es_settings(defaults: dict, template: str) -> str:
    return template.replace("@THEME@", defaults["theme"])


def build(schema: Path, destdir: Path, source: Path = HERE) -> list[Path]:
    """Write the whole of /usr/share/arcade under destdir; return the files written."""
    defaults = load(source / "defaults.json")
    check(defaults)
    share = destdir / SHARE
    written: dict[Path, str | Path] = {
        share / "defaults.json": source / "defaults.json",
        share / "profile.schema.json": schema,
        share / "retroarch" / "autoconfig" / f'{defaults["controlblock"]["device"]["name"]}.cfg':
            retroarch_autoconfig(defaults),
        share / "retroarch" / "retroarch.cfg":
            retroarch_config(defaults, (source / "templates" / "retroarch.cfg").read_text(encoding="utf-8")),
        share / "emulationstation" / "es_input.cfg": es_input(defaults),
        share / "emulationstation" / "es_settings.cfg":
            es_settings(defaults, (source / "templates" / "es_settings.cfg").read_text(encoding="utf-8")),
    }
    for layout in sorted((source / "layouts").glob("*.json")):
        written[share / "layouts" / layout.name] = layout
    for shader in sorted((source / "shaders").rglob("*")):
        if shader.is_file():
            written[share / "shaders" / shader.relative_to(source / "shaders")] = shader
    for path, content in written.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, Path):
            shutil.copyfile(content, path)
        else:
            path.write_text(content, encoding="utf-8")
    return sorted(written)


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print(__doc__.strip().splitlines()[2].strip(), file=sys.stderr)
        return 2
    try:
        for path in build(Path(argv[0]), Path(argv[1])):
            print(path)
    except (DefaultsError, KeyError, OSError, json.JSONDecodeError) as error:
        print(f"generate.py: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
