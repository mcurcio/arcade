# The platform packages

The platform part builds three Debian packages from [`packages/`](../packages/):

| Package | Architecture | Layer | What it holds |
|---|---|---|---|
| [`arcade-controlblock`](#arcade-controlblock) | arm64 | L1 | petrockblog's ControlBlock driver, its unit and configuration, the boot settings it needs (`arcade.txt`), the power-switch handler, the kernel pin |
| [`arcade-defaults`](#arcade-defaults) | all | L3 | `/usr/share/arcade/`: the defaults the agent lays the profile over, EmulationStation and RetroArch defaults, shaders, the profile schema; the frontend user and its unit |
| [`arcade`](#arcade) | all | meta | depends on the whole release at exact versions |

Where they sit among the layers is in [the architecture](architecture.md#the-layers). No package
here reads the profile; only the agent does ([boundaries](architecture.md#boundaries)).

## Input mapping

A cabinet's controls pass through three levels, each a table the next one reads
([the profile's controls](profile.md#controls) are the overrides of each level):

```
ControlBlock input --(1. wiring)--> panel position --(2. layout per system, 3. per game)--> RetroPad button --> core
cb1.p1.b4                           p1.b4                                                    y
```

1. **Wiring**: which ControlBlock input is which place on the panel. The release's wiring
   (`defaults.json`'s `wiring`) is the identity: input `cb1.p<N>.<pin>` is position `p<N>.<pin>`.
   A profile changes only the inputs a cabinet wired differently (`controls.wiring`).
2. **Layout per system**: which panel position drives each RetroPad button, for every game of a
   system. The release names one layout per system (`defaults.json`'s `layouts`, the files in
   `layouts/`); a profile picks another named layout or moves single buttons
   (`controls.systems.<system>`).
3. **Per game**: the same for one game (`controls.games."<system>/<rom stem>"`), plus its core.

Layouts are written for player 1 (`p1.*`); the agent applies the same map to player 2. The agent
turns the result into RetroArch remap files ([how](agent.md#retroarch-remap-files)): a remap moves
the button RetroArch's joypad autoconfig gave each input to the RetroPad button the layout wants,
so the autoconfig (the "bind" of each pin, below) is a fixed base and only the remaps change.

### The panel

Positions are named for a panel of up to eight buttons per player. The release's layouts assume
this arrangement; a cabinet arranged otherwise rewires (level 1) rather than rewriting layouts:

```
  stick    b1  b2  b3  b7        start   coin
           b4  b5  b6  b8
```

### The release's layouts

| Layout | Used by | RetroPad button: position |
|---|---|---|
| `arcade` | arcade | b: b1, a: b2, y: b3, x: b4, l: b5, r: b6, l2: b7, r2: b8 (the cores' Button 1 to 8 in panel order) |
| `six-button` | named by a game | y: b1, x: b2, l: b3, b: b4, a: b5, r: b6 (Capcom: punches on top, kicks below) |
| `neogeo` | named by a game | b: b4, a: b5, y: b6, x: b8 (A B C D along the bottom) |
| `nes`, `gb`, `pcengine` | nes, gb, pcengine | b: b1, a: b2 |
| `snes` | snes | y: b1, x: b2, l: b3, b: b4, a: b5, r: b6 |
| `megadrive` | megadrive | l: b1, x: b2, r: b3, y: b4, b: b5, a: b6 (Genesis Plus GX: X Y Z on top, A B C below) |
| `gba` | gba | b: b1, a: b2, l: b4, r: b6 |
| `psx` | psx | as `snes`, plus l2: b7, r2: b8 |
| `atari2600` | atari2600 | b: b1 (fire), l: b7, r: b8 (difficulty switches) |
| `n64` | n64 | y: b1, b: b2, l2: b3, l: b4, r: b6 (B A Z on top; no C buttons, which sit on an analog stick) |

Every layout also maps select to `p1.coin` and start to `p1.start` (a layout replaces the system's
map, so these must be in each). Which RetroPad button each core treats as which of its own buttons
was taken from the cores' documented defaults, not tried on a cabinet: adjust a layout, or override
it in the profile, where a game disagrees.

### Hotkeys

Hold `enable`, press the action ([the profile's hotkeys](profile.md#fields)). The release's
defaults, on player 1's side: enable coin, exit start, menu b3, reset b2, save-state b6,
load-state b5, state slot next and previous on the stick's right and left (RetroPie's
choices: hotkey with X, B, R, L, right, left, given this panel's binds). The agent writes them per
core ([how](agent.md#hotkeys-and-shaders)); the RetroArch base config carries the same ones.

## arcade-defaults

Everything is in `/usr/share/arcade/`, built by
[`packages/arcade-defaults/generate.py`](../packages/arcade-defaults/generate.py) from
`defaults.json` and the files beside it:

| File | What | Read by |
|---|---|---|
| `defaults.json` | The ControlBlock's gamepad (`controlblock.device`, `controlblock.pins`, `controlblock.players`), the wiring, hotkeys, a layout and a shader per system, the theme, the update window ([format](agent.md#the-defaults-the-agent-reads)) | the agent |
| `layouts/<name>.json` | `{"description", "buttons": {"<retropad>": "p1.<control>"}}` | the agent |
| `shaders/crt-pi.glslp`, `shaders/lcd3x.glslp`, `shaders/glsl/` | GLSL shader presets and their shaders: crt-pi for the arcade and console systems, lcd3x for gb and gba | the agent's per-core presets (`#reference`) |
| `profile.schema.json` | [`schema/profile.schema.json`](../schema/profile.schema.json), copied at build | the agent ([which schema](agent.md#which-schema-checks-a-profile)) |
| `retroarch/autoconfig/ControlBlock Arcade Gamepad.cfg` | RetroArch's joypad autoconfig for both ControlBlock pads, generated from `pins` | RetroArch, through [the frontend's prepare step](#the-frontend) |
| `retroarch/retroarch.cfg` | RetroArch base settings plus the default hotkeys | arcade-retroarch ([below](#what-the-other-packages-read)) |
| `emulationstation/es_input.cfg` | EmulationStation's input config: the ControlBlock pad (matched by name) and a keyboard, generated from `pins` | EmulationStation, seeded by [the prepare step](#the-frontend) |
| `emulationstation/es_settings.cfg` | EmulationStation's first settings (theme `carbon-2021`, screensaver dim after ten minutes, gamelists saved on exit) | EmulationStation, seeded by the prepare step |

`defaults.json` is the one home of the ControlBlock facts; the autoconfig, the base config's
hotkeys and `es_input.cfg` are derived from it, so they cannot disagree. `generate.py` refuses a
`defaults.json` whose button numbers or axes do not match the gamepad.

The shaders come from [libretro/glsl-shaders](https://github.com/libretro/glsl-shaders) at commit
`a35069864b4bf30f8c8e740d57206543fb7e745e` (crt-pi, GPL-2.0-or-later; lcd3x, public domain),
copied into `packages/arcade-defaults/shaders/` with only the preset's shader path changed. GLSL
presets need RetroArch's `gl` video driver, which the base config sets.

### How the gamepad is numbered

RetroArch's udev joypad driver numbers a device's buttons by walking its key codes upward from
`BTN_MISC` (after the keyboard arrows), and SDL's Linux joystick driver, which EmulationStation
uses, walks them upward from `BTN_JOYSTICK`; the arcade gamepad has only keys from `BTN_A` (0x130)
to `BTN_START` (0x13b), so both number them alike (read in RetroArch `38ebdfd16c4d7b0bc86313b9885a146eb0585707`
`input/drivers_joypad/udev_joypad.c` and SDL2 `0000a4b07a9cf42ec8327bc2a5e466253a432b49`
`src/joystick/linux/SDL_sysjoystick.c`). Axes are numbered the same way: `ABS_X` is 0, `ABS_Y` 1.

| Pin | evdev (upstream) | Button / axis | RetroPad bind (autoconfig) | EmulationStation |
|---|---|---|---|---|
| b1 (SW1) | `BTN_A` | 0 | a | a (accept) |
| b2 (SW2) | `BTN_B` | 1 | b | b (back) |
| b3 (SW3) | `BTN_C` | 2 | x | x |
| b4 (SW4) | `BTN_X` | 3 | y | y |
| b5 (SW5) | `BTN_Y` | 4 | l | leftshoulder |
| b6 (SW6) | `BTN_Z` | 5 | r | rightshoulder |
| b7 (SW7) | `BTN_TL` | 6 | l2 | lefttrigger |
| b8 (SW8) | `BTN_TR` | 7 | r2 | righttrigger |
| coin | `BTN_SELECT` | 10 | select | select, hotkeyenable |
| start | `BTN_START` | 11 | start | start |
| up, down | `ABS_Y` 0, 4 | axis 1 −, + | up, down | up, down |
| left, right | `ABS_X` 0, 4 | axis 0 −, + | left, right | left, right |

The board's extra inputs A and B (`BTN_TL2`, `BTN_TR2`, buttons 8 and 9) have no pin name in the
profile and are left unbound.

### The frontend

`arcade-frontend.service` (the name the agent stops and starts,
[restarting the frontend](agent.md#restarting-the-frontend)) runs `/usr/bin/emulationstation` as
the user `arcade` on tty1: a logind session (`PAMName=login`) gives it the DRM device and the input
devices, and `SDL_VIDEODRIVER=kmsdrm` makes SDL draw through KMS with no X. It conflicts with
`getty@tty1.service`, starts after the agent's first-boot message (which ends by itself on the
first converge, [the first-boot message](agent.md#the-first-boot-message)) and after the NFS mounts
(`remote-fs.target`), restarts on exit, and is enabled at install but never started, stopped or
restarted by a maintainer script (the agent runs apt and handles the frontend itself).

Before each start, `arcade-frontend-prepare` (as the frontend user) adds what is missing and never
fails the start:

1. links `~/.emulationstation` to `/opt/retropie/configs/all/emulationstation` when that folder's
   parent exists and the link does not (RetroPie's layout, where the agent edits the theme line);
2. seeds `es_settings.cfg` when there is none;
3. seeds `es_input.cfg` when there is none, or adds the ControlBlock pad's entry to one that lacks
   it (without an input config EmulationStation opens its configuration screen, which a panel
   with no keyboard cannot finish);
4. keeps `~/.config/retroarch/autoconfig/ControlBlock Arcade Gamepad.cfg` equal to the release's
   (RetroArch's default autoconfig folder, which RetroPie links into its config tree); a
   reconfiguration of the pad from EmulationStation's menu is undone at the next start, as the
   profile is where controls change.

### The frontend user

`arcade-defaults`' postinst creates the user `arcade` (home `/home/arcade`, a locked password, in
the groups `video`, `render`, `input` and `audio` that exist) and the folders
`/home/arcade/RetroPie/{roms,BIOS,saves,media}` where they do not exist; mounted shares keep their
owner. The user is kept when the package is removed.

### What the other packages read

The emulators part's packages are expected to:

- start EmulationStation with `/usr/bin/emulationstation` (RetroPie's launcher) and keep its
  configuration in `/opt/retropie/configs/all/emulationstation`;
- include `/usr/share/arcade/retroarch/retroarch.cfg` at the top of RetroArch's main config
  (`#include "/usr/share/arcade/retroarch/retroarch.cfg"`), so saves go to the saves folder (the ROM
  share is read-only), the agent's remaps, overrides and presets load, and the default hotkeys apply.
  RetroArch keeps the first value it reads for a key, so the include wins over the main config's own
  keys. arcade-retropie-config puts the line there ([configuration on the
  cabinet](emulators.md#configuration-on-the-cabinet)), and [the release's install
  check](release.md#the-install-check) checks it with arcade-defaults installed;
- install the `carbon-2021` theme (`/etc/emulationstation/themes/carbon-2021`), the release's default `ThemeSet`.

## arcade-controlblock

### ControlBlockService2

The driver is [petrockblog/ControlBlockService2](https://github.com/petrockblog/ControlBlockService2)
at commit `1a6337fec86932197567a1449946812165532ccd` (2026-08-06), the pin's one home being
[`fetch-upstream.sh`](../packages/arcade-controlblock/fetch-upstream.sh), with two of the submodules
that commit names, fmt and plog. Neither googletest (upstream's own tests) nor the bundled jsoncpp
is fetched: [`system-jsoncpp.patch`](../packages/arcade-controlblock/system-jsoncpp.patch) builds the
driver against Debian's `libjsoncpp` instead, since Debian policy forbids an embedded copy of a
library Debian ships and lintian's `embedded-library` check fails the build on one. Its
licence allows use and redistribution **for non-commercial purposes only**, like four of the cores
([licences](../README.md#licence)); the package's copyright file carries it.

### ControlBlock facts

Read in that commit's source:

- **Bus.** The board's inputs are two MCP23S17 port expanders per board on SPI0, chip select 0, at
  hardware addresses set by the solder jumpers SJ1 and SJ2. The driver talks to them through the
  kernel's `spidev` (`/dev/spidev0.0`; mode 0, 8 bits per word) with its own small library
  (`src/lib/mcp23s17`), not the bcm2835 library older versions used, so it does not touch the
  SoC's registers and works on the Pi 5's RP1. SPI needs `dtparam=spi=on`.
- **GPIO.** The power switch uses libgpiod on `/dev/gpiochip0`: line 18 is the switch (input),
  line 17 the "power on" signal (output, held high while the driver runs). It builds against
  libgpiod 2's C++ bindings when `gpiodcxx/chip.hpp` exists (Debian trixie's `libgpiod-dev`
  2.2.1 has them) and the 1.x API otherwise. That `gpiochip0` is the Pi 5's 54-line RP1 bank is
  upstream's statement (a comment in `PowerSwitch.cpp`); the reports that kernel 6.6 broke the
  driver date from when the Pi 5's header was `gpiochip4`.
- **Build.** CMake 3.10 or newer, a C++17 compiler, `libgpiod-dev` (and, patched, `libjsoncpp-dev`); Doxygen only for the optional
  docs. The single test (`MCP23S17PathTest`) runs at build.
- **Run.** As root, needing `/dev/spidev0.0`, `/dev/gpiochip0` and `/dev/uinput`. It reads
  `/etc/controlblockconfig.cfg` (JSON with comments), polls every 25 ms, logs to
  `/tmp/controlblock.log`, and when the switch turns off runs `/etc/controlblockswitchoff.sh &`
  (upstream's says `shutdown -h now`). Both paths are fixed in the source.
- **Gamepads.** In `arcade` mode each board makes two uinput devices named
  `ControlBlock Arcade Gamepad` (bus USB, vendor 1, product 1, version 4), player 1's first:
  SW1 to SW8 report `BTN_A BTN_B BTN_C BTN_X BTN_Y BTN_Z BTN_TL BTN_TR`, start `BTN_START`, coin
  `BTN_SELECT`, the extra inputs A and B `BTN_TL2` and `BTN_TR2`, and the stick `ABS_X`/`ABS_Y`
  from 0 to 4, centred at 2 (`ArcadeGamepad.cpp`, `UInputGamepadArcade.cpp`).
- **Power.** Upstream's installer sets `usb_max_current_enable=1`: a Pi 5 fed through the board's
  header cannot learn its supply's rating. Reports say a Pi 5 may need its own supply instead.

### The driver

What the package ships:

| Path | What |
|---|---|
| `/usr/bin/controlblock` | The driver, built with debhelper's CMake support and Debian's hardening flags |
| `/etc/controlblockconfig.cfg` | One board (jumpers 0, 0), `arcade` gamepads, two pads, power switch on; a second board disabled. A conffile |
| `/etc/controlblockswitchoff.sh` | The switch-off hook: hands over to `power-off`. A conffile |
| `/usr/lib/arcade-controlblock/power-off` | [The power switch](#the-power-switch) handler |
| `/usr/lib/systemd/system/arcade-controlblock.service` | The unit |
| `/usr/lib/modules-load.d/arcade-controlblock.conf` | Loads `uinput` at boot |
| `/usr/share/arcade-controlblock/arcade.txt` | [arcade.txt](#arcadetxt)'s content |
| `/etc/apt/preferences.d/arcade-controlblock-kernel.pref` | [The kernel pin](#the-kernel-pin). A conffile |

The unit waits up to 30 s for `/dev/spidev0.0` and `/dev/gpiochip0` (`udevadm wait`), runs the
driver, and retries every 10 s on failure. It is enabled at install and never started, stopped or
restarted by a maintainer script: SPI works only after the reboot `arcade.txt` asks for, and a
restart could drop the "power on" line. A new or upgraded driver runs from the next boot.

### The power switch

The switch-off hook runs `power-off`, which waits while any process holds a blocking `shutdown`
inhibitor (read from `systemd-inhibit --list`; arcade-agent holds one while apt and its writes run,
[the inhibitor lock](agent.md#the-inhibitor-lock)), then runs `systemctl poweroff`. After 30
minutes it powers off anyway. It reads the inhibitors itself because `systemctl poweroff` run by
root from a service ignores them, and with `--check-inhibitors=yes` it also refuses while another
user is logged in, which the frontend user always is.

The driver's unit has no default dependencies, so a shutdown does not stop it: it goes in systemd's
final kill, after the other units and the mounts. Stopped earlier, it would release line 17 while
filesystems are mounted, and the board could cut power then.

### arcade.txt

The base image's `config.txt` ends with `include arcade.txt`, and the image ships an empty
`/boot/firmware/arcade.txt` ([the boot partition](image.md#the-boot-partition)). The postinst writes the package's
copy over it when they differ (a temporary file, then a rename), creates `/run/reboot-required`
and adds the package to `/run/reboot-required.pkgs`; removal empties it again. The agent reboots
the cabinet when its install created that file ([rebooting for a package](agent.md#rebooting-for-a-package)),
so on the first converge the panel works after one automatic reboot. It is a maintainer
script and not a file dpkg owns because the image's empty file would otherwise be a locally changed
conffile, which the agent's `--force-confold` keeps, and because the boot partition is FAT. It sets
`dtparam=spi=on` and `usb_max_current_enable=1`.

### The kernel pin

`arcade-controlblock-kernel.pref` pins `linux-image-rpi-2712`, `linux-headers-rpi-2712` and
`linux-base-rpi-2712` (Raspberry Pi's trixie archive) to `1:6.18.65-1+rpt1` at priority 999: apt
upgrades to exactly that version and never past it, and leaves a newer kernel already installed
alone (only a priority of 1000 or more downgrades). That version is the one the archive served
when this release's packages were checked; the driver itself does not build against the kernel.
**Unproven on hardware**: nothing here has run with this kernel on a ControlBlock.

[`check-kernel-pin.py`](../packages/arcade-controlblock/check-kernel-pin.py) runs in CI, in
`checks.yml`'s lint job on every push (a live check: it must not skip with a cached platform
build), and `publish` waits for it: it fails when the pinned version is no longer in the archive
and warns when a newer one is there. Moving
the pin is a change to `kernel.pref` after the new kernel has been tried with the board.

## arcade

`arcade` depends on `arcade-agent`, `arcade-controlblock` and `arcade-defaults` at exactly its own
version (`= ${binary:Version}`), and on `arcade-emulationstation`, `arcade-retroarch` and
`arcade-runcommand` at exactly the versions [`emulators/modules.json`](../emulators/modules.json)
records for them: emulator packages carry their own `<upstream>+arcade<N>` versions
([emulators](emulators.md#versions-and-the-inputs-lock)). `build-deb.sh` writes those into the
build's `debian/emulators.depends` with [`emulator-depends.py`](../packages/emulator-depends.py),
which uses the emulators part's own version rule, and `debian/rules` passes them to
`dh_gencontrol` as `${arcade:Emulators}`. It recommends nothing: the cores are the profile's
choice, and the agent installs them ([packages](agent.md#packages)).

## Building

```bash
packages/build-deb.sh arcade-defaults [VERSION] [OUTDIR]       # any machine with debhelper and python3
packages/build-deb.sh arcade [VERSION] [OUTDIR]
packages/build-deb.sh arcade-controlblock [VERSION] [OUTDIR]   # on arm64 Debian trixie: also git, cmake, libgpiod-dev, libjsoncpp-dev
```

`VERSION` is the Debian version ([how a release tag maps to it](profile.md#release-tags-and-package-versions));
default `$ARCADE_VERSION`, else `0.0.0~dev`. `OUTDIR` defaults to `packages/dist/` (ignored by
git). The script runs the unit tests (unless `ARCADE_SKIP_TESTS=1`), copies the package to a
temporary folder, adds a generated `debian/changelog`, the repository's schema (arcade-defaults) or
the fetched upstream source (arcade-controlblock), and runs `dpkg-buildpackage`; the tree never
holds a version or a build. No `-dbgsym` packages are made.

Changing a default: edit `defaults.json`, a layout or a template, run the tests, and update this
page (the tables above) in the same commit. Bumping the driver: [`fetch-upstream.sh`](../packages/arcade-controlblock/fetch-upstream.sh)'s
header.

## Tests

```bash
python3 -I -m unittest discover -s packages/tests -v    # from the repository root; no root, no network
```

They check `defaults.json` against the schema's patterns (wiring, hotkeys, layouts, names, the
window) and against the gamepad (button numbers and axes), that every system has a layout and a
shader whose files exist, that the example profile's layouts, shaders and theme exist, the
generated files, the prepare step (seed, merge, leave alone), `power-off` against a fake
`systemd-inhibit` and `systemctl`, the kernel pin and dpkg's version order, the metapackage's
dependencies, the units and the pins. They run once per push, as the `platform` step of
[`checks.yml`](../.github/workflows/checks.yml)'s `unit` job, which the pipeline's `publish` waits
for ([release](release.md#the-pipeline)).

## CI

[`.github/workflows/platform.yml`](../.github/workflows/platform.yml), `workflow_call` (inputs
`version` and `epoch`, the build's `SOURCE_DATE_EPOCH`) and `workflow_dispatch`, one job on
`ubuntu-24.04-arm`: in the frozen trixie toolchain ([`release/tools.Dockerfile`](../release/tools.Dockerfile),
the cabinet's libraries rather than the runner's Ubuntu ones; [reproducible bytes](release.md#reproducible-bytes)),
the three packages built, `lintian --fail-on error`; then the packages checked (count,
architecture, version, the metapackage's dependency, an aarch64 driver binary, the schema copy),
installed in a fresh trixie container (the image `ARG TRIXIE` in that file names) by
[`install-check.sh`](../packages/install-check.sh) (dependencies resolve, the driver's libraries
load, the user and its folders, `arcade.txt` written and emptied, the units pass `systemd-analyze
verify`, the prepare step seeds). A release uploads them as the artifact `debs-platform`; a
preview saves them as the cache entry `debs-platform-v1-<tag>-<build id>` and, after the install
check passed, a proof of that check on exactly that entry. The pipeline skips the job while both
exist, and runs only the install check when the entry exists without its proof
([release.md#caches-and-proofs](release.md#caches-and-proofs)). The kernel pin is checked in
`checks.yml` ([the kernel pin](#the-kernel-pin)).

Locally, the arch:all packages build on any Debian with debhelper; the driver's recipe can be
proven on amd64 by building a copy with `Architecture: amd64` in its `debian/control`.

## Not proven without hardware

- That the driver runs on a Pi 5 with the pinned kernel: SPI on `/dev/spidev0.0`, the power switch
  on `gpiochip0` lines 17 and 18, the gamepads' names and numbering as above.
- That releasing line 17 lets the board cut power, and so whether the final-kill ordering is
  needed and enough; that a 30-minute ceiling on the wait suits a slow upgrade.
- That EmulationStation (RetroPie's, on SDL2 with `kmsdrm`) runs from the unit on tty1, and that
  RetroArch's `gl` driver with crt-pi holds full speed at the cabinet's resolution.
- That each core treats the RetroPad buttons as the layouts assume.
- `usb_max_current_enable=1` with the cabinet's supply.
