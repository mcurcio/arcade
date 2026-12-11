# Architecture

arcade turns a Raspberry Pi 5 with a petrockblog ControlBlock into an arcade cabinet that is flashed
once and changed afterwards only through apt and one profile. This page describes the design as
planned; each part's page (`docs/<part>.md`) says what of it is built. Why it is shaped this way is
in [decision 0001](decisions/0001-arcade-architecture.md).

## The layers

| Layer | Contents | Installed by | Changes when |
|---|---|---|---|
| L0 base image | Raspberry Pi OS Lite (trixie, arm64), SSH, NFS client, cloud-init (NoCloud), `arcade-agent`, `/usr/share/keyrings/arcade-archive-keyring.gpg`, `/boot/firmware/arcade.conf`, `config.txt` with `include arcade.txt` and an empty `arcade.txt` | flashing | rarely: a new base image |
| L1 platform | `arcade-controlblock` (driver, its unit, `arcade.txt`, the kernel pin), `arcade-emulationstation`, `arcade-retroarch`, `arcade-runcommand` | apt | the profile's `release` changes |
| L2 cores | `arcade-lr-<core>`, one libretro core each | apt | the profile's `systems` change |
| L3 defaults | `arcade-defaults`, in `/usr/share/arcade/`: EmulationStation settings, RetroArch defaults, shaders per system, ControlBlock wiring, a control layout per system, hotkeys, the profile schema | apt | the profile's `release` changes |
| L4 profile | one cabinet's values | the agent, laid over L3 at render time | its owner edits it |

`arcade` is a meta package that depends on L1, L3 and `arcade-agent` at exact versions (its own for
the release's packages, the recorded `<upstream>+arcade<N>` for the emulator packages); the cores
stay optional so the profile chooses them.

Dependencies point one way: the profile names a release, the release's packages carry defaults, the
agent combines the two. No package reads the profile; only the agent does. No package knows about a
particular cabinet.

## On the cabinet

- **Users.** The cloud-init user (from `user-data` on the boot partition) is the admin login. The
  frontend runs as a dedicated user `arcade` (home `/home/arcade`, RetroPie's layout:
  `~/RetroPie/roms/<system>`, `~/RetroPie/BIOS`), started by a systemd unit on tty1 with KMS/DRM and
  no X.
- **Mounts.** The profile's `roms`, `bios`, `saves` and `media` NFS shares are mounted by systemd
  mount units the agent writes, under the `arcade` user's tree
  ([docs/profile.md](profile.md#paths-on-the-cabinet)).
- **Power.** The ControlBlock's power switch asks for a shutdown; while the agent converges it holds a
  systemd inhibitor lock, so the shutdown waits until apt and rendering are done.

## Boot and converge

1. First boot: cloud-init applies the user, password, network and SSH key from the boot partition.
2. A boot unit runs `dpkg --configure -a` before anything else, so a power cut during an upgrade heals.
3. `arcade-agent-boot.timer` starts `arcade-agent.service` (oneshot) 30 s after every boot, once the
   network is up, and `arcade-agent.timer` nightly at a random time inside the profile's
   `updates.window`; a failed run is retried. On first boot tty1 shows a "setting up" message while
   it converges.
4. The agent's reconcile loop, idempotent and safe to interrupt:
   1. read `/boot/firmware/arcade.conf` (`profile=<URL>`, `http://`, `https://` or `file://`);
   2. fetch the profile and validate it against the schema of the release it names (the copy in
      `arcade-defaults`, or before any release is installed the copy bundled with the agent); on any
      failure keep the last good profile in `/var/lib/arcade-agent/` and log why;
   3. wait until EmulationStation is idle (no emulator running) and take the inhibitor lock;
   4. write the apt source for the named release, `apt-get update`, install `arcade=<version>` and
      `arcade-lr-<core>` for the listed systems, remove cores no longer listed; downgrade only to
      exactly the named version;
   5. render settings: L3 defaults, then the profile (controls into RetroArch remap files per core and
      per game, a game's core into runcommand's per-ROM setting, shaders, theme); EmulationStation's
      own state (favourites, last played, gamelists) is never touched;
   6. write and start the NFS mount units;
   7. restart the frontend only if something changed; log a one-line JSON result to the journal;
   8. reboot, while still idle, when a package it installed asked for one: the first converge does,
      because the ControlBlock's SPI setting works only after a reboot.

## Releases

Every pull request and every push to `main` runs `pipeline.yml`, which calls each part's reusable
workflow as a graph of jobs, each starting as soon as what it reads exists and skipped when a cache
entry or a proof already covers its exact inputs
([release.md#the-pipeline](release.md#the-pipeline) has the jobs):

1. **Packages and emulators** build on `ubuntu-24.04-arm`, own packages in a frozen Debian trixie
   toolchain. A preview keeps them as cache entries named by what they are built from, so an
   unchanged package is never built again; emulator packages rebuild only when their pin or build
   recipe changes, and a version a release already holds is taken from that release.
2. **Repository**: assembles every package into a flat apt repository with `apt-ftparchive`
   (`Packages`, `Release`, `InRelease`, `Release.gpg`), signs it, checks it with apt and a cabinet's
   install, and uploads `apt-pubkey` (ASCII-armored and dearmored `.gpg`) and, for a release,
   `apt-repo`. Releases sign with the stable key in the repository secret `APT_SIGNING_KEY`, whose
   public half is committed, and fail without it; a preview signs with an ephemeral key and never
   sees the stable one.
3. **Image**: builds the base image with rpi-image-gen and `arcade-agent`; a release bakes the
   committed stable key and uploads `image` (`arcade-base-<version>.img.xz` and its `.sha256`), a
   preview writes its own run's key into a cached image and uploads nothing.
4. **Publish**, on a push to `main` only and only once the repository-wide checks pass:
   semantic-release computes the version from the Conventional Commits and publishes the release
   `vX.Y.Z`, holding the apt repository files and the image, then CI reads it back from its URL as
   apt will. Until `1.0.0` each release is marked as a GitHub prerelease. A pull request stops before
   publishing: it proves the release would build and install.

Versions: arcade's own packages carry the release version (`0.1.0`; an unpublished preview build
uses `0.1.0~prc<build id>`, a hash of what the packages are built from:
[versions](release.md#versions)); emulator packages carry `<upstream>+arcade<N>`.

A cabinet's apt source for release `<tag>` is the flat repository
`https://github.com/mcurcio/arcade/releases/download/<tag>/ ./`, `Signed-By:` the keyring above.

## Boundaries

| Part | Owns | Must never |
|---|---|---|
| foundation | the profile schema, the docs' front matter, repository-wide checks | describe a particular cabinet |
| agent | reading, validating and applying the profile on the cabinet | need anything beyond Debian's `python3`; touch EmulationStation's own state |
| image | L0: the base image and its boot partition defaults | carry any release's packages besides `arcade-agent`, or any credential |
| platform | L1 driver, L3 defaults, the `arcade` meta package | read the profile |
| emulators | L1 frontend and L2 cores as packages | ship assets whose licence does not allow it |
| release | the pipeline, repository assembly, signing, versions | publish a private key or an unsigned repository |
