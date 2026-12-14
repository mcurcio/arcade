# 0001: The arcade architecture

- Status: accepted, 2026-12-11. Premises marked below are still to prove on hardware.
- Deciders: the cabinet's owner.

## Problem

A Raspberry Pi 5 arcade cabinet with a petrockblog ControlBlock needs an operating system, a
frontend, emulators and per-cabinet settings. The previous setup was a Raspberry Pi 4 Ansible playbook
that installed everything onto a running system: it drifted, needed a controller to push from, and is
wrong for the Pi 5 (the `wiringpi` library, ControlBlockService v1, `/boot/config.txt`). There is no
official RetroPie image for the Pi 5.

## Requirements

| # | Requirement | The owner's words |
|---|---|---|
| R1 | A public, open-source product, with one cabinet's settings kept and applied separately | "public and open source, with my personal config stored and applied separately" |
| R2 | Reflash rarely; deliver change as packages | "minimize reflashing the disk … distribute package updates (apt via GitHub release artifacts) … keep the base OS as minimal as possible and release a small set of layered packages for the higher order configurations" |
| R3 | The image can be customised at flash time | "the OS needs to support customization so I can inject user, passwd, networks, ssh keys" |
| R4 | Controls have sensible ControlBlock defaults, overridable per system and per game | "the config profile json likely needs to include controller mapping customizations … sensible defaults around the control block platform, but certain system (or roms!) might need further customization" |
| R5 | No particular configuration tool is required | "no strong feelings about ansible … open to other technologies" |
| R6 | Updates run nightly, only while the frontend is idle | (decided with the owner) |
| R7 | ROMs, BIOS, saves and media live on an NFS share, never in an image | (decided with the owner) |
| R8 | Boots from an SD card | (decided with the owner) |
| R9 | No management UI; the endpoint only serves the profile | "drop the admin package idea" |
| R10 | Ten systems: arcade, NES, SNES, Mega Drive (with Master System and Game Gear), Game Boy (and Color), Game Boy Advance, PlayStation, PC Engine, Atari 2600, and Nintendo 64 optionally | (decided with the owner) |

## Decisions

1. **A thin base image (L0)**: Raspberry Pi OS Lite (trixie, arm64), SSH, NFS client, cloud-init,
   `arcade-agent` and the release signing key, built with rpi-image-gen. First boot needs the network
   and converges from the profile, so a fresh card and an old cabinet reach the same state the same
   way (R2, R8).
2. **cloud-init NoCloud on the boot partition** (`user-data`, `network-config`, `meta-data`), the format
   Raspberry Pi OS trixie and Raspberry Pi Imager already use, carries the user, password, network and
   SSH key (R3). The cloud-init user is the admin login; the frontend runs as its own user `arcade`.
3. **Layered Debian packages from signed flat apt repositories on GitHub Releases** (R1, R2): L1
   platform, L2 one package per core, L3 defaults, and a meta package `arcade` pinning L1 and L3 at its
   own version. Own packages carry the release version; emulator packages `<upstream>+arcade<N>`,
   rebuilt only when their pin moves.
4. **A pulled profile (L4) names the release** (R1): the agent reads `profile=<URL>` from
   `/boot/firmware/arcade.conf` (HTTP, or `file://` for a profile on the boot partition), installs
   exactly that release, and lays the profile over the release's defaults. Deploying is changing
   `release`; rolling back is changing it back. Nothing pushes into the cabinet.
5. **An agent, not a configuration-management tool** (R5): a reconcile loop in Python's standard
   library, idempotent and safe to interrupt, run at first boot and nightly in the profile's window
   once no emulator is running, holding a systemd inhibitor lock while it works (R6).
6. **Controls in three levels** (R4): ControlBlock wiring, a layout per system, and per game (keyed
   `<system>/<rom stem>`, optionally choosing the core), rendered as RetroArch remap files and
   runcommand's per-ROM core.
7. **NFS mounts as systemd units** written by the agent from the profile (R7).
8. **GPL-3.0**, as RetroPie-Setup. Cores that allow only non-commercial redistribution are named in
   the README.
9. **EmulationStation, RetroArch, runcommand and the cores are built with RetroPie-Setup** at a pinned
   commit and captured as packages, rather than ported by hand.

## Rejected alternatives

| Alternative | Why not | What it would have cost |
|---|---|---|
| Keep the Ansible playbook, ported to the Pi 5 | Installs onto a live system and drifts; needs a controller and SSH reachability; the owner is open to other tools (R5) | A rewrite anyway (every Pi 4 assumption is wrong) plus the drift and the push path |
| A fat image with everything baked in | Every change to a core or a default is a reflash (against R2) | A multi-gigabyte image per release and a trip to the cabinet each time |
| An off-the-shelf distribution (Batocera, Recalbox) | Its own read-only OS and update channel, which do not take Debian packages, so neither the ControlBlock packaging nor a pinned release layers onto it | Losing apt, the profile and the GPL'd, reviewable recipe |
| Installing RetroPie-Setup on the cabinet at first boot | Hours of compiling on every new card, and the result depends on upstream on that day | Non-reproducible cabinets and a first boot measured in hours |
| A web UI on the cabinet or a management service | The owner dropped it (R9) | A service to secure and maintain for one user |
| The cabinet pulling a profile from a public place | Would publish the owner's paths and choices (R1) | Leaking the home's layout into the open |
| A hosted apt repository (a package host, GitHub Pages) | Another service and credential; GitHub Releases already hold versioned, immutable assets | Running and paying for a second place releases live |
| Customizing the published Raspberry Pi OS Lite image (loop-mounted and changed in a chroot, or CustomPiOS) | L0 is already Raspberry Pi OS Lite, built by rpi-image-gen, Raspberry Pi's supported tool for custom images, from declarative layers at a pinned rpi-image-gen commit, against the live archives. A published image is a dated blob, patched imperatively after the fact, so the change to it is neither declared nor reviewable in the repository ([decision 0002](0002-ci-build-graph.md)) | An unreviewable patch step, and builds that change whenever the published image does |
| Keeping Raspberry Pi's cloud-init distro class, with `userconf-pi` installed and the frontend user moved off uid 1000 | That class makes the first user by renaming the uid-1000 account ([first boot](../image.md#first-boot)); keeping it means a second package and a uid convention only to reach what Debian's class does with `useradd` | One more package and an ordering rule between the frontend user and the admin |

## Premises still to prove on hardware

| Premise | Why it is uncertain | If it fails |
|---|---|---|
| The ControlBlock driver (ControlBlockService2) works on the Pi 5 on the kernel the release pins | Reports say kernel 6.6 broke it, with no confirmed fix | The kernel pin moves, or the package carries a patch to the driver |
| The Pi 5 starts reliably when powered through the ControlBlock | Reports say it does not | The Pi is powered directly; the power switch's shutdown signal still goes through the board |
| The RetroPie-Setup modules build on trixie arm64 for the Pi 5 and package cleanly | No official Pi 5 image; many extras no longer build | A fallback core per system, or a module patched in `emulators/` |
| EmulationStation runs well on KMS/DRM on tty1 without X, started by a systemd unit | Not yet run on this OS release | A different start path for the frontend |
| cloud-init NoCloud on the boot partition applies user, password, network and SSH key on first boot of the built image | The seed format is Raspberry Pi OS's; CI boots the built image's root in a VM under a Debian kernel and proves it there ([the boot test](../image.md#the-boot-test)), not yet on a Pi | The image part changes its cloud-init configuration |
| The inhibitor lock holds the ControlBlock's power-switch shutdown until the agent finishes | The driver's shutdown path is not yet read on the Pi 5 | The driver's shutdown command is wrapped to wait |
| Theme, shader and bezel assets can be redistributed | Shaders are GPL; themes and art vary | Assets without a clear licence are fetched on the cabinet at render time, not shipped |
