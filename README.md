# arcade

Open-source software for a Raspberry Pi 5 arcade cabinet with a petrockblog ControlBlock: a thin SD
card image that is flashed once, Debian packages layered on it (the ControlBlock driver, RetroPie's
EmulationStation, RetroArch and libretro cores, the product's defaults) published as signed apt
repositories on this repository's GitHub Releases, and an on-device agent that converges the cabinet
from a profile kept outside this repository.

**Status: pre-release.** Nothing here has run on a cabinet yet. The layout, the profile contract and
the CI are being built; what is proven only on hardware is listed in
[decision 0001](docs/decisions/0001-arcade-architecture.md#premises-still-to-prove-on-hardware).

## How it fits together

| Layer | What | Changes by |
|---|---|---|
| L0 base image | Raspberry Pi OS Lite (trixie, arm64), SSH, NFS client, cloud-init, `arcade-agent`, the release signing key | reflashing, rarely |
| L1 platform | `arcade-controlblock`, `arcade-emulationstation`, `arcade-retroarch`, `arcade-runcommand` | apt, by release |
| L2 cores | `arcade-lr-<core>`, one per libretro core | apt, by the profile's systems |
| L3 defaults | `arcade-defaults`: settings, wiring, a control layout per system, hotkeys, shaders, the profile schema | apt, by release |
| L4 profile | one cabinet's values: release, systems, NFS mounts, control overrides, theme | the profile's owner |

The profile names a release; the agent installs exactly that release, renders the defaults with the
profile laid over them, mounts ROMs, BIOS, saves and media over NFS, and restarts the frontend only
when something changed. It runs at first boot and nightly, only while no game is running.
[docs/architecture.md](docs/architecture.md) has the whole picture; [docs/profile.md](docs/profile.md)
is the profile reference.

## Systems

| System key | System | Core (package `arcade-lr-<core>`) | Core licence |
|---|---|---|---|
| `arcade` | Arcade | `fbneo` (FinalBurn Neo), `mame2003-plus` (MAME 2003-Plus) | non-commercial, both |
| `nes` | NES | `fceumm` | GPL-2.0 |
| `snes` | SNES | `snes9x` | non-commercial |
| `megadrive` | Genesis, Master System, Game Gear | `genesis-plus-gx` | non-commercial |
| `gb` | Game Boy, Game Boy Color | `gambatte` | GPL-2.0 |
| `gba` | Game Boy Advance | `mgba` | MPL-2.0 |
| `psx` | PlayStation | `pcsx-rearmed` | GPL-2.0 |
| `pcengine` | PC Engine / TurboGrafx-16 | `beetle-pce-fast` | GPL-2.0 |
| `atari2600` | Atari 2600 | `stella2014` | GPL-2.0 |
| `n64` | Nintendo 64 (optional) | `mupen64plus-next` | GPL-2.0 |

## Licence

This repository's own code and documentation are licensed under the GNU General Public License
version 3 ([LICENSE](LICENSE)), as RetroPie-Setup is.

The packages a release publishes contain third-party software under its own licences, each shipped in
the package's `/usr/share/doc/<package>/copyright`. **Four cores allow only non-commercial
redistribution and use**: FinalBurn Neo, MAME 2003-Plus, Snes9x and Genesis Plus GX. Publishing them
in this public repository's releases is allowed by those licences; selling them, or a cabinet that
includes them, is not. Leave their systems out of a profile, or choose another core, if that matters
to you.

No ROMs, BIOS files, saves or game data are in this repository, its images or its releases, and none
will be. You supply your own over NFS.

## Building

Everything builds in GitHub Actions on arm64 runners: a pull request builds and checks everything a
release holds, and a merge to `main` publishes the release ([release](docs/release.md)). The repository-wide checks run anywhere with Python 3:

```bash
pip install -r scripts/requirements-checks.txt
python3 scripts/check-schema.py   # the schema, the example profile, the schema's test profiles
python3 scripts/check-links.py    # every relative link and anchor in the Markdown
```

[AGENTS.md](AGENTS.md) says how to build, test and change each part.

## Using it

Flash a release's `arcade-base-<version>.img.xz` to an SD card, put your user, password, network and
SSH key in the boot partition's cloud-init files (`user-data`, `network-config`, `meta-data`, the
format Raspberry Pi Imager writes), put your profile in `/boot/firmware/profile.json` or point
`/boot/firmware/arcade.conf` at an HTTP URL that serves it, and boot. First boot needs the network.
