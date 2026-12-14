# The agent

`arcade-agent` applies a cabinet's [profile](profile.md) on the cabinet. It is the only program that
reads the profile; it combines it with the release's defaults (`arcade-defaults`, in
`/usr/share/arcade/`) and writes the settings RetroArch, runcommand and EmulationStation read. It is
Python 3's standard library only, so it needs nothing the base image lacks. The source is in
[`agent/`](../agent/); where it sits in the system is in
[the architecture](architecture.md#boot-and-converge).

## Commands

| Command | What it does |
|---|---|
| `arcade-agent run` | One converge ([the reconcile loop](#the-reconcile-loop)); prints one JSON line. `--max-wait SECONDS` (default 3600) is how long it waits for the cabinet to be idle. Needs root. |
| `arcade-agent check-profile [PATH-OR-URL]` | Validates a profile (default: the one `arcade.conf` names) with the bundled schema, or `--schema FILE`. Exit 0 when valid; each error is printed as `<JSON pointer>: <message>`. Needs no root. |
| `arcade-agent render --dry-run [--profile PATH-OR-URL] [--contents]` | Lists every file the profile and the installed defaults render to (create, change, remove, unchanged), and with `--contents` prints them. Writes nothing. |

The hidden `--root DIR` (before the command) runs against a scratch tree instead of `/`; the tests
and dry runs on a workstation use it:

```bash
mkdir -p /tmp/cab/boot/firmware && cp examples/profile.example.json /tmp/cab/boot/firmware/profile.json
python3 -I -c 'import sys; sys.path.insert(0, "agent"); from arcade_agent.cli import main; sys.exit(main())' \
  --root /tmp/cab render --dry-run --contents
```

## The reconcile loop

`run` does the steps of [the architecture](architecture.md#boot-and-converge) in this order. Every
step compares what is with what should be and changes only the difference, so a second run with
the same profile changes nothing and restarts nothing. Files are written atomically (temporary
file, `fsync`, rename): a power cut leaves the old or the new file.

1. **Read** `/boot/firmware/arcade.conf`: `key=value` lines, `#` comments; the last `profile=` wins;
   default `file:///boot/firmware/profile.json`.
2. **Fetch** the profile (`http`, `https` or `file`; 30 s timeout, at most 1 MiB) and
   **validate** it ([which schema](#which-schema-checks-a-profile)). If it cannot be fetched, is not
   JSON or does not validate, the agent logs why and converges the last good profile
   (`/var/lib/arcade-agent/profile.json`) instead; with no last good profile it stops
   (`no-profile`) and changes nothing.
3. **Wait for idle** ([waiting for idle](#waiting-for-idle)), then take
   [the inhibitor lock](#the-inhibitor-lock) and check idle once more (a game may have started in
   between). Busy after `--max-wait`: result `busy`, nothing changed, the next timer run tries again.
4. **Packages** ([packages](#packages)).
5. **Render** ([what the agent renders](#what-the-agent-renders)).
6. **Mounts** ([NFS mounts](#nfs-mounts)) and [the timer window](#the-timer).
7. **Frontend** ([restarting the frontend](#restarting-the-frontend)); then, if the profile was
   fetched and everything succeeded, save it as the last good profile, and print the result.

The result is one line of JSON on standard output, which the journal keeps
(`journalctl -u arcade-agent -o cat`), and a copy in `/var/lib/arcade-agent/last-result.json`:

```json
{"agent":"arcade-agent","changed":["install arcade=0.1.0","/opt/retropie/configs/nes/FCEUmm/FCEUmm.rmp"],"errors":[],"frontend":"started","profile":"fetched","profile_url_scheme":"file","release":"v0.1.0","result":"applied","schema":"bundled","seconds":41.2,"warnings":[]}
```

`result` is `applied`, `unchanged`, `busy`, `failed` or `no-profile`. The exit status is 0 for
`applied`, `unchanged` and `busy` with no errors, else 1 (so an invalid profile shows as a failed
unit even though the last good one was converged). `profile` says which profile was converged:
`fetched` or `last-good`. `reboot` appears only when a package asked for one
([rebooting for a package](#rebooting-for-a-package)).

### Which schema checks a profile

A profile is validated against the schema of the release it names, which that release's
`arcade-defaults` ships at `/usr/share/arcade/profile.schema.json`. The candidates, in order; the
profile is valid if one of them accepts it:

1. the installed `arcade-defaults`' schema, when its version is the named release's;
2. the copy bundled in the agent package, when no release is installed yet (first boot);
3. the named release's own schema: the agent downloads that release's `arcade-defaults` with
   `apt-get download` through a private sources list and lists directory (so the cabinet's apt
   state is untouched, and apt checks the repository's signature as for an install) and reads the
   schema out of it with `dpkg-deb -x`.

The bundled copy, `agent/arcade_agent/data/profile.schema.json`, must equal
[`schema/profile.schema.json`](../schema/profile.schema.json) byte for byte; a unit test fails
otherwise. After changing the schema: `cp schema/profile.schema.json agent/arcade_agent/data/`.

The validator (`agent/arcade_agent/schema.py`) implements exactly
[the schema subset](profile.md#the-schema-subset) and raises on any other keyword, so a schema that
leaves the subset fails loudly instead of being half-checked.

### Waiting for idle

The cabinet is busy while a game runs: a process whose name is `retroarch` or `runcommand.sh`, or
whose command line contains `runcommand.sh` (runcommand starts every emulator, and every core here
runs in RetroArch). EmulationStation alone counts as idle. The agent polls `/proc` every 30 s up to
`--max-wait`.

### The inhibitor lock

From the idle check to the end of the converge the agent holds a blocking systemd inhibitor
(`systemd-inhibit --what=shutdown:sleep --mode=block`, kept alive by a child process that the agent
stops when it is done), so a shutdown asked for through logind waits for apt and the writes. It is
also released if a step fails.

### Packages

The agent writes `/etc/apt/sources.list.d/arcade.sources` for the named release:

```
Types: deb
URIs: https://github.com/mcurcio/arcade/releases/download/<tag>/
Suites: ./
Signed-By: /usr/share/keyrings/arcade-archive-keyring.gpg
```

(a `Suites` ending in `/` and no `Components` is a flat repository, sources.list(5)), runs
`apt-get update`, and reads that release's `Packages` index as apt stored it after checking its
signature (`apt-get indextargets`, `apt-helper cat-file`). From it, from `dpkg-query` and from the
profile's systems, a pure function (`apt.plan_packages`) computes the plan:

- install `arcade=<the release's version>` (refused if the repository has another version), and
  `arcade-lr-<core>` at the repository's version for each core of each listed system (refused if one
  is missing), plus every installed `arcade*` package the repository carries, at its version, so
  apt moves them all together;
- remove `arcade-lr-*` cores of systems no longer listed;
- name only `arcade` and `arcade-*` packages, and only versions from the named release's repository;
  `--allow-downgrades` is passed only when the plan holds a downgrade, so a downgrade happens only to
  exactly the release the profile names.

The runner executes it with `apt-get install -y --no-install-recommends` and `remove -y`, with
`DEBIAN_FRONTEND=noninteractive`, `--force-confdef --force-confold` (keep edited conffiles, never
ask) and `DPkg::Lock::Timeout=600` (wait for another apt run instead of failing).

## What the agent renders

The release's defaults first, then the profile, as [the profile page](profile.md#controls) orders
them. Every format below was read in the upstream source, at these commits:

| Upstream | Commit | Files read |
|---|---|---|
| RetroArch, RetroPie's fork, tag `retropie-v1.19.0` (what RetroPie-Setup builds) | `0832a8d18b90ebdfd3948748d5615a74b667828b` | `configuration.c`, `gfx/video_shader_parse.c`, `libretro-common/file/config_file.c` |
| RetroArch upstream (same rules) | `38ebdfd16c4d7b0bc86313b9885a146eb0585707` | the same, plus `input/input_driver.c` |
| RetroPie-Setup | `27e63d151fedabcbf7d7c56c79bfe24a9480214b` | `scriptmodules/supplementary/runcommand/runcommand.sh`, `scriptmodules/helpers.sh`, `scriptmodules/emulators/retroarch.sh`, `scriptmodules/inifuncs.sh` |
| libretro-core-info | `eac3a2784d428444aa2bd472039b5c5540141af1` | `<core>_libretro.info` (`corename`) |
| petrockblog ControlBlockService2 | `1a6337fec86932197567a1449946812165532ccd` | `src/controlblock/gamepads/ArcadeGamepad.cpp` |

### RetroArch remap files

A remap file (`.rmp`) is a RetroArch config file of lines `input_player<N>_btn_<bind> = "<id>"`
(`configuration.c`, `input_remapping_load_file`). `<bind>` is the RetroPad button the *input
device* is bound to (`b y select start up down left right a x l r l2 r2 l3 r3`), and `<id>` is the
RetroPad button the *core* then receives: libretro's `RETRO_DEVICE_ID_JOYPAD_*` number (B 0, Y 1,
SELECT 2, START 3, UP 4, DOWN 5, LEFT 6, RIGHT 7, A 8, X 9, L 10, R 11, L2 12, R2 13, L3 14, R3 15), or
`-1` for "does nothing". A missing line keeps the bind's own button.

RetroArch looks for a game's remap, then its folder's, then its core's
(`config_load_remap`): `<input_remapping_directory>/<core name>/<rom name without extension>.rmp`,
`.../<core name>/<folder name>.rmp`, `.../<core name>/<core name>.rmp`, where `<core name>` is the
core's `library_name` (its `.info` file's `corename`). RetroPie points `input_remapping_directory`
at each system's config folder (`defaultRAConfig` in `helpers.sh`), so the agent writes:

- per system, for each of its cores: `/opt/retropie/configs/<system>/<core name>/<core name>.rmp`;
- per game: `/opt/retropie/configs/<system>/<core name>/<rom stem>.rmp`, for the game's `core`, or
  for each core of its system when it names none (only when the game sets a layout or buttons).

The names (`agent/arcade_agent/systems.py`): fbneo `FinalBurn Neo`, mame2003-plus `MAME 2003-Plus`,
fceumm `FCEUmm`, snes9x `Snes9x`, genesis-plus-gx `Genesis Plus GX`, gambatte `Gambatte`, mgba
`mGBA`, pcsx-rearmed `PCSX-ReARMed`, beetle-pce-fast `Beetle PCE Fast`, stella2014 `Stella 2014`,
mupen64plus-next `Mupen64Plus-Next`.

How a file's lines are computed, for player `N` (1 and 2):

1. The effective button map: the stick (`up`, `down`, `left`, `right` on `p1.*`), then the layout
   (the profile's `layout` or the release's default layout for the system), then the profile's
   buttons; for a game, its own `layout` replaces the system's layout and buttons, and its buttons go
   on top. When two buttons land on one position, the more specific level wins; two at the same
   level give a warning.
2. The effective wiring: the release's wiring, then `controls.wiring`.
3. For every ControlBlock input on player `N`'s gamepad: its bind (from the defaults' `pins`) is the
   line's `<bind>`; the panel position it is wired to, through the map, gives the RetroPad button
   (`<id>`); a position no button uses gives `-1`, so an unused button does nothing.

A remap cannot move an input to another gamepad, so an input wired to the other player's position
is left at `-1` with a warning. The same map is written for player 2, on `p2` (the profile writes
maps for player 1, [button maps](profile.md#button-maps)).

### Hotkeys and shaders

Both go in files the agent alone writes, per core, in RetroArch's menu config directory
(`rgui_config_directory`, which under RetroPie is `/opt/retropie/configs/all/retroarch/config`,
since RetroPie links `~/.config/retroarch` there in `retroarch.sh`):

- `<core name>/<core name>.cfg`, a core override (`config_load_override`): the hotkeys as
  `input_<bind>_btn = "<button number>"`, or `input_<bind>_axis = "<axis>"` for a stick position,
  with RetroArch's bind names (`DECLARE_META_BIND` in `configuration.c`): enable `enable_hotkey`,
  exit `exit_emulator`, menu `menu_toggle`, reset `reset`, pause `pause_toggle`, save-state
  `save_state`, load-state `load_state`, state-slot-next `state_slot_increase`, state-slot-prev
  `state_slot_decrease`, fast-forward `toggle_fast_forward`, screenshot `screenshot`. Hotkeys are
  read from player 1's gamepad, so a hotkey on a `p2.*` position, or one no player-1 input is wired
  to, is left out with a warning.
- `<core name>/<core name>.glslp` (or `.slangp`, whichever the release ships), a shader preset that
  RetroArch loads automatically for the core (`video_shader_load_auto_shader_preset` searches the menu
  config directory first): one line `#reference "/usr/share/arcade/shaders/<name>.<ext>"`. For
  `none`, no preset is written.

### runcommand per-ROM emulators

runcommand keeps per-ROM emulator choices in `/opt/retropie/configs/all/emulators.cfg`, as lines
`<key> = "<emulator>"` (its `iniSet` format), where `<key>` is `clean_name "<system>_<rom stem>"`:
`/` becomes `_`, then every character outside `[a-zA-Z0-9_-]` is dropped, and `<emulator>` is the
RetroPie module id, `lr-<core>` (`get_sys_command`, `default_emulator`, `clean_name` in
`runcommand.sh`). runcommand also writes this file when someone picks an emulator from its menu, so
the agent edits only its own keys: it sets the keys of games with a `core`, removes keys it set
before that the profile no longer names (it remembers them in `state.json`), and leaves every other
line as it is.

### The theme

`frontend.theme` (or the release's default theme) is the `ThemeSet` line of EmulationStation's
settings, `/opt/retropie/configs/all/emulationstation/es_settings.cfg` (RetroPie links
`~/.emulationstation` there): `<string name="ThemeSet" value="<theme>" />`. Only that line is set;
favourites, last played, gamelists and every other setting are never touched. EmulationStation
writes this file when it exits, so the agent stops the frontend before changing it.

### The defaults the agent reads

From `arcade-defaults` (owned by the platform part):

- `/usr/share/arcade/defaults.json`:

  ```json
  {
    "controlblock": {
      "pins": {"b1": {"retropad": "b", "button": 0}, "up": {"retropad": "up", "axis": "-1"}},
      "players": {"cb1.p1": 1, "cb1.p2": 2, "cb2.p1": 3, "cb2.p2": 4}
    },
    "wiring": {"cb1.p1.b1": "p1.b1"},
    "hotkeys": {"enable": "p1.coin", "exit": "p1.start"},
    "layouts": {"snes": "snes"},
    "shaders": {"arcade": "crt-pi"},
    "theme": "carbon-2021",
    "updates": {"window": "03:00-05:00"}
  }
  ```

  `pins` gives, for each ControlBlock pin, the RetroPad bind the release's joypad autoconfig gives
  it and its button number (or axis) as RetroArch numbers the gamepad; `players` says which RetroArch
  player each ControlBlock connector's gamepad is (default as shown). ControlBlockService2's arcade
  gamepad reports pins `b1`-`b8` as `BTN_A BTN_B BTN_C BTN_X BTN_Y BTN_Z BTN_TL BTN_TR`, `start` as
  `BTN_START`, `coin` as `BTN_SELECT` and the stick as `ABS_X`/`ABS_Y` (`ArcadeGamepad.cpp`).
- `/usr/share/arcade/layouts/<name>.json`: `{"description": "...", "buttons": {"<retropad>": "p1.<control>"}}`.
- `/usr/share/arcade/shaders/<name>.glslp` (or `.slangp`).
- `/usr/share/arcade/profile.schema.json`.

Without `defaults.json` (before any release is installed) the agent renders only the runcommand
lines, mounts and the timer, and warns.

## NFS mounts

For each of the profile's `mounts`, a systemd mount unit in `/etc/systemd/system/`, named as
`systemd-escape --path` names its mount point (`home-arcade-RetroPie-roms.mount` for
`/home/arcade/RetroPie/roms`; [the mount points](profile.md#paths-on-the-cabinet)): `Type=nfs`,
`What=` the share, `Options=` the profile's options or the agent's default (`ro` for `roms` and
`bios`, `rw` for `saves` and `media`), after `network-online.target`, `WantedBy=remote-fs.target`.
The agent runs `systemctl enable --now` on every one at each converge (which also mounts a share
that was down at boot), restarts a unit whose file changed, and disables and stops a unit before
deleting it when its mount leaves the profile. Mount points that do not exist are created, owned
like `/home/arcade`; without a share they are the local folders.

## The timer

Two timers start `arcade-agent.service`:

- `arcade-agent-boot.timer` runs it 30 s after every boot (a fresh card sets itself up; later boots
  heal), with no random delay. It is a timer of its own because systemd adds a timer's
  `RandomizedDelaySec=` to every trigger in that timer, `OnBootSec=` included: in one timer with the
  nightly window, a fresh card would wait up to the window's length on the "setting up" screen.
- `arcade-agent.timer` runs it nightly. The agent writes the profile's `updates.window` (or the
  release's default, or `03:00-05:00`) as `/etc/systemd/system/arcade-agent.timer.d/window.conf`:
  `OnCalendar=` at the window's start, `RandomizedDelaySec=` its length less a minute,
  `FixedRandomDelay=true` (one random point per cabinet). A window that ends before it starts wraps
  past midnight.

A run that fails is retried by the service itself ([the units](#the-units)).

## Rebooting for a package

Some packages take effect only after a reboot and say so the Debian way, by creating
`/run/reboot-required`: `arcade-controlblock` does when it writes the ControlBlock's SPI setting
into `arcade.txt` ([docs/platform.md](platform.md#arcadetxt)), so on the first converge the panel
works only after one. When that file appears during the agent's own install, the agent remembers it
(`/run/arcade-agent/reboot-pending`) and, once a converge succeeds, releases the inhibitor lock,
checks once more that no game is running and schedules a reboot a minute later
(`systemctl reboot --when=+1min`), so the result line is logged first. The result then carries
`"reboot":"scheduled"`; if a game started meanwhile, `"reboot":"deferred: <why>"` and a later
converge in the same boot reboots. A `/run/reboot-required` that existed before the agent's install
(an administrator's upgrade) is left to the administrator. `/run` is emptied by the reboot, so the
reboot happens once.

## Restarting the frontend

The frontend is `arcade-frontend.service` (shipped by the platform part). The agent stops it at
most once per converge, before installing packages, editing EmulationStation's settings or changing
a mount, and at the end starts it again; when it changed something without stopping it (a remap, a
preset) it restarts it; when nothing changed it leaves it alone. It is started again even when a
step failed, so a failed converge never leaves a dark screen. Before the platform is installed the
unit does not exist and this step is skipped.

## Paths the agent writes

| Path | What |
|---|---|
| `/var/lib/arcade-agent/profile.json` | The last good profile (mode 0600) |
| `/var/lib/arcade-agent/state.json` | The files and runcommand keys the agent wrote, so it removes only its own |
| `/var/lib/arcade-agent/last-result.json` | The last result line |
| `/etc/apt/sources.list.d/arcade.sources` | The release's apt source |
| `/etc/systemd/system/*.mount`, `/etc/systemd/system/arcade-agent.timer.d/window.conf` | Mount units, the timer window |
| `/opt/retropie/configs/<system>/<core name>/*.rmp` | Remaps |
| `/opt/retropie/configs/all/retroarch/config/<core name>/*` | Hotkey overrides, shader presets |
| `/opt/retropie/configs/all/emulators.cfg` | Its own lines only |
| `/opt/retropie/configs/all/emulationstation/es_settings.cfg` | The `ThemeSet` line only |
| `/home/arcade/RetroPie/{roms,BIOS,saves,media}` | Mount points |

Rendered files are written and removed only under `/opt/retropie/configs` and
`/etc/systemd/system`; the agent refuses any other path. A file it never wrote is never removed. A
new file takes its directory's owner; a changed file keeps its owner and mode.

## The units

| Unit | What |
|---|---|
| `arcade-agent.service` | `Type=oneshot`, `arcade-agent run`, after `network-online.target` and `arcade-dpkg-repair.service`. No `[Install]`: the timers start it. A run that exits non-zero (`failed`, `no-profile`, or an invalid profile) is retried (`Restart=on-failure`) after 2 min, then with a delay growing to 30 min; the start limit (12 starts in 6 h) ends the retries after about four hours of failures, and a timer run after that window, or a reboot, starts afresh. `systemctl reset-failed arcade-agent` clears the limit by hand. |
| `arcade-agent-boot.timer` | 30 s after every boot ([the timer](#the-timer)). Enabled. |
| `arcade-agent.timer` | Nightly in the window ([the timer](#the-timer)). Enabled. |
| `arcade-dpkg-repair.service` | `dpkg --configure -a` early in every boot, before the agent and the frontend, so a power cut during an upgrade heals. Enabled. |
| `arcade-setup-message.service` | [The first-boot message](#the-first-boot-message). Enabled. |

### The first-boot message

While `/var/lib/arcade-agent/profile.json` does not exist (the card has never converged),
`arcade-setup-message.service` shows on tty1 that the cabinet is setting itself up and how to follow
along over SSH (`journalctl -fu arcade-agent`), redrawn every 5 s in case a getty clears the screen.
It stops redrawing, without touching the screen, as soon as `arcade-frontend.service` is active or
someone has logged in on tty1, and the unit conflicts with the frontend, so the message never draws
over EmulationStation or an admin's console; after a failed first converge it stays until one of
those happens. The script opens tty1 afresh for every redraw rather than taking it as the unit's
standard output, since `getty@tty1` starts beside it and hangs the terminal up, after which a
descriptor opened earlier cannot write; a redraw that cannot write is skipped. A subshell opens it
write-only, so tty1 never becomes the unit's controlling terminal.
It stops when the first converge succeeds and is skipped on every later boot.

## The Debian package

`arcade-agent_<version>_all.deb`, from `agent/debian/` with debhelper (compat 13): the package
in `/usr/lib/arcade-agent/arcade_agent/`, the command `/usr/bin/arcade-agent` (`python3 -I`), the
units in `/usr/lib/systemd/system/`. Depends: `python3`, `systemd`, `nfs-common`, `apt`.

```bash
agent/build-deb.sh [VERSION] [OUTDIR]   # needs build-essential, debhelper, dpkg-dev, python3
```

`VERSION` is the Debian version ([how a release tag maps to it](profile.md#release-tags-and-package-versions));
default `$ARCADE_VERSION`, else `0.0.0~dev`. `OUTDIR` defaults to `agent/dist/` (ignored by git). The
script runs the unit tests, then builds on a copy of `agent/` with a generated `debian/changelog`, so
the tree never holds a version.

The maintainer scripts enable both timers, the repair unit and the message unit (this also works in
the image build's chroot) but never start, stop or restart a unit (`dh_installsystemd --no-start
--no-stop-on-upgrade --no-restart-after-upgrade`): the agent itself runs apt, and a postinst
restarting `arcade-agent.service` would wait on the very converge that is installing it.

## Tests

```bash
python3 -I -m unittest discover -s agent/tests -t agent -v   # from the repository root; no root, no network
```

Fakes replace apt, dpkg, systemd, `/proc` and the clock (`agent/tests/helpers.py`): a recording
command runner with scripted answers, a scratch cabinet tree with release defaults, a fake clock.
They cover each step and the safety rules: an invalid or unreachable profile keeps the last good
one; nothing happens without a profile or while a game runs (also one started just before the
lock); the lock is released on failure; a failed install restarts the frontend and keeps the last
good profile; a downgrade only to the named release's versions; only `arcade*` packages named;
files the agent never wrote are left alone; a second run changes nothing. Also the validator against
every profile in `schema/tests/` and the example, the bundled schema copy, the formats above, the
units and the package description.

## CI

[`.github/workflows/agent.yml`](../.github/workflows/agent.yml), `workflow_call` (inputs `version`,
the Debian version, and `epoch`, the build's `SOURCE_DATE_EPOCH`) and `workflow_dispatch`: the
`.deb` built on `ubuntu-24.04-arm` in the frozen trixie toolchain
([reproducible bytes](release.md#reproducible-bytes)), checked
(version, architecture, the packaged agent validates the example profile). A release uploads it as
the artifact `debs-agent`; a preview saves it as the cache entry `debs-agent-v1-<tag>-<build id>`,
and the pipeline skips the job while that entry exists. On a skipped build the example profile's
check is covered by the repository job's install check, or its proof, which hashes the example
([release.md#caches-and-proofs](release.md#caches-and-proofs)). The unit tests run once per push, as the `agent` step of
[`checks.yml`](../.github/workflows/checks.yml)'s `unit` job, which the pipeline's `publish` waits
for ([release](release.md#the-pipeline)).

## Not proven without hardware

- That RetroArch on the cabinet reads the files where this page says (the paths follow RetroPie's
  layout; the emulators part decides where RetroArch's config lives).
- That `defaults.json`'s pins and button numbers match the ControlBlock gamepad as RetroArch numbers
  it (the platform part owns them).
- That the ControlBlock power switch's shutdown honours the inhibitor: logind lets root override a
  blocking inhibitor, so the power-switch handler must ask for the shutdown in a way that waits.
- apt against a GitHub release download URL as a flat repository (redirects to the asset host).
