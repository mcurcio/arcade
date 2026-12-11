# Emulators

The emulators part builds L1's frontend packages and L2's cores ([architecture](architecture.md#the-layers))
from RetroPie-Setup's own module scripts, pinned at a full commit, for a Raspberry Pi 5 running
Raspberry Pi OS (trixie, arm64). Everything lives in `emulators/`; CI runs it in
[`.github/workflows/emulators.yml`](../.github/workflows/emulators.yml).

**Status.** The scripts, the packaging and the configuration tool are written and unit-tested; the
whole chain (RetroPie-Setup's scripts, capture, debhelper, dpkg-shlibdeps) has run on amd64 for
`arcade-retropie-common`, `arcade-runcommand` and `arcade-lr-fceumm` as a smoke test, and those
three installed with apt in a fresh container: the trigger seeded the configuration, removal and
reinstall behaved as [below](#configuration-on-the-cabinet) says. No arm64 build
and no package on a cabinet has been proven yet: that is the first run of `emulators.yml`, and then
hardware ([decision 0001](decisions/0001-arcade-architecture.md#premises-still-to-prove-on-hardware)).

## The packages

| Package | RetroPie-Setup module | Installs | Depends on (besides dpkg-shlibdeps' libraries) |
|---|---|---|---|
| `arcade-retropie-common` | (its shared layout) | `/opt/retropie/lib`, the shared folders, `arcade-retropie-config` | `python3` |
| `arcade-runcommand` | `runcommand` (and `kmsxx`, which its install builds) | `/opt/retropie/supplementary/runcommand`, `.../kmsxx` | `arcade-retropie-common`, `dialog`, `fbi`, `fbset` |
| `arcade-retroarch` | `retroarch` | `/opt/retropie/emulators/retroarch`, shaders, assets, core info, the input udev rule | `arcade-retropie-common` |
| `arcade-emulationstation` | `emulationstation` | `/opt/retropie/supplementary/emulationstation`, `/usr/bin/emulationstation`, the default theme | `arcade-retropie-common`, `arcade-runcommand`, `xmlstarlet` |
| `arcade-lr-<core>` | `lr-<core>` | `/opt/retropie/libretrocores/lr-<core>` | `arcade-retropie-common`, `arcade-retroarch`, `arcade-runcommand` |

The cores are the ones in the [README](../README.md#systems): `fbneo`, `mame2003-plus`, `fceumm`,
`snes9x`, `genesis-plus-gx`, `gambatte`, `mgba`, `pcsx-rearmed`, `beetle-pce-fast`, `stella2014`
(RetroPie-Setup's `main` Stella core; its `lr-stella` is experimental) and the optional
`mupen64plus-next`. Package names are the RetroPie module ids with `arcade-` in front, so a core's
package is `arcade-lr-<core id>` as the profile names it ([profile](profile.md#release-tags-and-package-versions)).
`emulators/tests/test_pins.py` holds this list to what the release needs.

## What is pinned

[`emulators/modules.json`](../emulators/modules.json) is the only place a pin lives:

- `retropie_setup.commit`: RetroPie-Setup, at a full commit, with its `__version` and commit date.
- `platform`: `rpi5`, RetroPie-Setup's `__platform` for every build.
- per module, `pins.<module id>`: the upstream repository, branch and full commit its scriptmodule
  builds from. build-module.sh writes each commit into the module's `rp_module_repo` line
  (RetroPie-Setup's own pinning field) and refuses to build if RetroPie-Setup has moved the module to
  another repository. runcommand pins `kmsxx` too, which its install builds.
- per module, `version`, `revision` and `inputs` ([below](#versions-and-the-inputs-lock)), and
  `depends`, `owned` and `optional`.

What is not pinned: a few things RetroPie-Setup's configure steps fetch from a branch head with no
commit of its own: retroarch's shaders (`RetroPie/common-shaders`, branch `rpi`), core info files
(`libretro/libretro-core-info`), joypad autoconfigs (`libretro/retroarch-joypad-autoconfig`) and
minimal assets (a tarball from `files.retropie.org.uk`), and EmulationStation's default theme
(`RetroPie/es-theme-carbon-2021`). Their commits at build time are recorded in each package's
`/usr/share/doc/<package>/sources.txt`, and the cache keeps them fixed until the module rebuilds.
The build container's Debian and Raspberry Pi OS packages are not pinned either: the container is
`debian:trixie` upgraded to the archive of the day.

## Versions and the inputs lock

An emulator package's version is `<upstream>+arcade<N>`:

- `<upstream>` is `<base>+git<YYYYMMDD>.<short commit>` of the module's pinned commit, where `<base>`
  is the nearest release tag (`git describe`), or the module's `base` field where tags do not say
  (retroarch's `1.19.0` from its `retropie-v1.19.0` branch, EmulationStation's `2.11.2`), or `0`.
  runcommand and `arcade-retropie-common` are RetroPie-Setup's own files: their upstream is
  RetroPie-Setup's `__version` and pin.
- `N` is `revision`, 1 for a new upstream version, raised whenever anything else the package is
  built from changes.

A version must never name two different builds, or apt would treat a rebuilt package as already
installed. So each module records `inputs`: a hash of the RetroPie-Setup pin, the platform, its own
`modules.json` entry (without `revision`) and every recipe file (`emulators/build`,
`emulators/debian` and `emulators/tools` for a module; `emulators/build`, `emulators/common` and
`emulators/tools` for `arcade-retropie-common`; tests excluded). `pins.py check`, run by the unit
tests and by the pipeline's `plan` job before anything builds, fails when a recorded hash is stale. The same
hash, with the version, is the module's cache key, so an unchanged module is restored from the
cache (or from a release that holds it), never rebuilt under its old version.

## How to bump

```bash
python3 emulators/tools/pins.py update                 # every module to its branch head; new versions
python3 emulators/tools/pins.py update lr-fbneo        # one module
python3 emulators/tools/pins.py retropie <commit>      # move RetroPie-Setup; every package's revision rises
python3 emulators/tools/pins.py bump lr-fbneo          # after changing how one module is built
python3 emulators/tools/pins.py bump --all             # after changing emulators/build, debian or tools
python3 emulators/tools/pins.py check                  # what CI checks
```

`update` and `retropie` need git and the network (treeless clones, a few seconds each). Commit
`modules.json` with the change that needed it, as `build(deps): ...` for a pin. Before moving
RetroPie-Setup, read its log for the modules here: a changed scriptmodule can change what a package
holds, which the [install test](#the-install-test) checks only in part.

## How a module is built

The pipeline's `plan` job ([release](release.md#the-pipeline)) runs `pins.py check` and looks for the
whole set of the current matrix in the cache ([the set and its index](#the-set-and-its-index)). Only
the modules no cached set holds are in `emulators.yml`'s build matrix, one job per module on
`ubuntu-24.04-arm` (`fail-fast: false`); with every module in a cached set, no build job runs.

1. Take the package from a published release, verified ([below](#from-a-published-release)); on a
   hit, skip to 4. This comes first, ahead of any cache entry, and a release that cannot be read or
   does not verify fails the job: it is never a reason to build.
2. Else restore `out/` from the module's own cache entry, the exact key the plan found under the
   module's key (`emulators-v1-<module>-<RetroPie-Setup commit>-<version>-<inputs>`, from
   `pins.py matrix`; the job checks `cache-matched-key`); on a hit, skip to 4.
3. Else, in a `debian:trixie` container, [`container.sh`](#the-build-container), then
   `build-module.sh <module> out`:
   - fetch RetroPie-Setup at its pin and write the module pins into its scriptmodules;
   - run `retropie_packages.sh <module> depends`, `sources`, `build` as root for the user `arcade`,
     with `__platform=rpi5 __has_kms=1 __has_binaries=0` (a container on a runner is no Pi:
     without these RetroPie-Setup would pick the legacy videocore graphics stack, and it publishes no
     trixie binaries);
   - snapshot the filesystem, run `install` and `configure`, snapshot again, and let
     [`capture.py`](../emulators/tools/capture.py) sort the difference ([below](#what-a-package-holds));
   - [`package.py`](../emulators/tools/package.py) copies the generic template
     [`emulators/debian/`](../emulators/debian) beside the stage, fills it in and runs
     `dpkg-buildpackage -b`; debhelper strips the binaries (no `-dbgsym` packages) and
     `dh_shlibdeps` computes the library dependencies against Raspberry Pi OS's packages.
4. Check the `.deb`'s name and version. A package that was built or fetched is saved to the cache
   under the module's key with the run's id and attempt appended (`<key>-<run id>-<attempt>`): a run
   cancelled while saving then reserves only its own key, which no later run asks for. Only a push
   or a pull request saves. `main`'s pushes queue in one concurrency group, so no two runs in
   `main`'s scope build one version side by side; the schedule and a run by hand, which have a group
   of their own, keep what they built in their artifacts only.
5. Upload `emu-<module>` (seven days); the job summary says whether it came from the cache, a
   release or a build, with its SHA-256.

Then `collect` and the [install test](#the-install-test). Pull requests read the entries `main`
saved; `main` never reads a pull request's, so a module a pull request built is built once more on
`main` after the merge, unless a release already holds it. Entries saved before saves carried a run
suffix are still found under their bare key.

### From a published release

A released version is canonical: once a release has published a package at a version, no other
bytes ever ship under that version. [`release/fetch-released-deb.py`](../release/fetch-released-deb.py)
reads every published `vX.Y.Z` release, newest first, verifying each one's `InRelease` with the
committed stable key ([release.md#signing](release.md#signing)) through `gpgv` and its `Packages`
against the signed SHA-256. It holds the rule in two places:

- **`fetch`, in the build job**, takes the module's package at exactly its version from the newest
  release that lists it, checked against `Packages`. These are bytes `main` itself built, signed and
  published, so a pull request and `main` may both take them, and they win over a cache entry of the
  same key. A version once released therefore never gets a second build, even after its cache entry
  is evicted, and a cold cache rebuilds only versions no release holds.
- **`check`, in `repo`**, compares every emulator `.deb` the run assembles, whichever way it came (a
  cached set skips the build job altogether), with the SHA-256 that a release's signed `Packages`
  lists for the same package and version; two releases that list one version with different bytes
  fail it too. On a release a difference fails the job, so it is never published; on a preview it is
  a warning that the next release would fail. The job summary lists each package as "the bytes of
  `<tag>`", "in no release" or `DIFFERS`. It runs on every run, proof or not: it reads two small
  files per release and takes about a second.

Either fails the job, and is never treated as a miss, when GitHub cannot be reached after five
tries (timeouts, resets, 408, 429 and 5xx are retried with backoff) or when a release does not
verify (a missing index file counts): not knowing whether a release holds a version is no licence to
build it. Re-run the job.

A difference should not arise, since the release's bytes come first and only `main`'s queued pushes
save entries in its scope. If one does, the summary names the package: delete the module entries
(`emulators-v1-<module>-...`) and the set entries (`emulators-set-v1-...`) that hold it, in the
repository's Actions caches, and re-run; the plan then misses the set and the build job fetches the
released bytes.

The script lives in `release/`, not `emulators/tools`, which is an input of every module.

### The set and its index

`collect` (ubuntu-24.04) runs when no cache entry holds the exact set. It restores the newest set
an index names (exactly), adds this run's `emu-*` packages, each in a folder named by its module
key, and drops any folder whose key is no longer in the matrix. It always uploads the result as the
artifact `emulators-set`. When every module of the matrix is in it, required and optional alike, it
saves it as the set entry `emulators-set-v1-<h(sorted module keys)>` and then the index
`emulators-set-index-v1-<exact set entry key>`, which holds the module key list. An incomplete set (an
optional module failed) is never saved, so one set key never names two contents, and earns no proof.
As module entries are, a set and its index are saved only by a push or a pull request
([above](#how-a-module-is-built)).

On a miss of the exact set, `plan` takes the newest index whose set entry still exists, restores it
(a few bytes) and builds only the modules the indexed set lacks. Keys and their formulas:
[release.md#caches-and-proofs](release.md#caches-and-proofs).

Locally, without an arm64 machine: `emulators/build/build-module.sh --dry-run <module> out` prints
the actions; inside a `debian:trixie` container (`container.sh`, then `build-module.sh`) the whole
chain runs on amd64 too, as the status above says, if `__cpu_flags=" "` replaces the Pi 5's
`-mcpu=cortex-a76` and a stand-in `gldriver-test` package is installed (Raspberry Pi publishes it for
arm64 only, and RetroPie-Setup wants it on an `rpi5`). Such packages are a test of the scripts, not
something to install.

## The build container

[`emulators/build/container.sh`](../emulators/build/container.sh) turns `debian:trixie` into
Raspberry Pi OS's userland: it adds `archive.raspberrypi.com`'s trixie repository, trusted through
the key committed beside it, upgrades, installs the build tools and creates the user `arcade`. The
committed key is the one in `raspberrypi-archive-keyring` 2025.1+rpt1; the older
`raspberrypi.gpg.key` download is the same key bound with SHA-1 signatures, which trixie's apt has
rejected since 2026-02-01.

### SDL2

On a Raspberry Pi, RetroPie-Setup builds its own SDL2 packages and installs them in place of the
distribution's. Here `own_sdl2 = "0"` makes it use Raspberry Pi OS's SDL2, so `dh_shlibdeps` names
a package the cabinet's apt can install from the same archive. Unproven on hardware: if
EmulationStation or RetroArch misbehave under KMS/DRM with the distribution's SDL2, packaging
RetroPie-Setup's SDL2 build (its `sdl2` module) is the fallback.

## What a package holds

capture.py sorts every path the module's install and configure created or changed:

| Change | Becomes |
|---|---|
| The module's tree (`/opt/retropie/<type>/<module>`, and any other install tree it created, such as `kmsxx`), anything outside `/opt/retropie/configs` and `/home` (`/usr/bin/emulationstation`, `/etc/emulationstation/themes`, `/etc/udev/rules.d/99-input.rules`), and the `owned` prefixes in `modules.json` (retroarch's shaders, assets and core info) | dpkg-owned files at their paths |
| Other files, folders and symlinks under `/opt/retropie/configs` and `/home/arcade` (a system's `retroarch.cfg`, ROM folders, `~/.emulationstation`) | seeds |
| Keys set in a system's `emulators.cfg`, `configs/all/retroarch-core-options.cfg` or `configs/all/autoconf.cfg` | ini keys |
| `<system>` entries added to `/etc/emulationstation/es_systems.cfg` | systems |

Seeds, ini keys and systems are the package's fragment, in
`/usr/share/arcade-retropie/fragments/<package>/` (`manifest.json` and `seeds/`). Git checkouts in
the captured trees are recorded in `sources.txt` and not packaged. `notes.txt` in the build log lists
anything capture skipped or that changed a path which existed before.

## Configuration on the cabinet

RetroPie-Setup's configuration is shared between modules and belongs to the frontend user, so
dpkg cannot own it: two cores seed the same `configs/nes/retroarch.cfg`, every core adds lines to
its systems' `emulators.cfg`, and the frontend, the owner and arcade-agent change these files
afterwards. Instead `arcade-retropie-common` declares a dpkg trigger on
`/usr/share/arcade-retropie/fragments`, so whenever a package adds or removes a fragment, its
postinst runs [`arcade-retropie-config apply`](../emulators/common/arcade_retropie_config.py), which
makes the system match the fragments installed now:

- **Seeds** are created when missing and owned by `arcade`. A seed is upgraded with its package
  only while the file is still exactly what was seeded, and removed with its package only then:
  a changed file is never overwritten or removed. A file that was there before is left alone.
  One seed gets a line of arcade's in front of its own content: RetroArch's main config
  (`configs/all/retroarch.cfg`) starts with
  `#include "/usr/share/arcade/retroarch/retroarch.cfg"`, arcade-defaults' base settings
  ([what the other packages read](platform.md#what-the-other-packages-read)). RetroArch keeps the
  first value it reads for a key, so they win over the keys RetroPie's seed sets; "exactly what was
  seeded" then means the seed with that line.
- **ini keys**: a package's own keys (its emulator lines) follow it; defaults (`default` emulator,
  core options, autoconf flags) are set only where the file has no value. A system's `default` that
  names a removed emulator is dropped, as RetroPie-Setup's `delEmulator` does; an `emulators.cfg`
  with no emulators left is removed.
- **es_systems.cfg** is rewritten from the installed packages' systems, sorted by name. It is
  generated, not state: EmulationStation's own state (gamelists, favourites, settings) is under
  `configs/all/emulationstation`, which is only ever seeded.
- Seeds under `~/RetroPie/roms`, `BIOS`, `saves` and `media` are skipped while that folder is a
  mount point: those are the profile's NFS shares ([profile](profile.md#paths-on-the-cabinet)),
  and dpkg never writes into them. MAME 2003-Plus's `hiscore.dat` and `cheat.dat`, which
  RetroPie-Setup copies into `BIOS/mame2003-plus`, stay in the core's tree under `metadata/` for the
  owner to copy to the share.

What it wrote is recorded in `/var/lib/arcade-retropie/state.json` (removed on purge). The tool is
idempotent and logs one JSON line of changed paths.

Which system's default emulator to use when RetroPie-Setup sets none (it sets none for `arcade`:
both FinalBurn Neo and MAME 2003-Plus add themselves with default 0) is not these packages' choice;
without one, runcommand asks on first launch.

### The frontend user

The packages are built for the user `arcade` with home `/home/arcade`: RetroPie-Setup writes the
user's home into paths (`es_systems.cfg`'s ROM folders, RetroArch's `system_directory`) at configure
time. The base image creates the user; the configuration tool leaves a seed root's if the user is
missing, and says so.

### arcade-retropie-common

Its own fragment carries the folders RetroPie-Setup's `setupDirectories` makes before any action
(`~/RetroPie/roms`, `~/RetroPie/BIOS`, `/opt/retropie/configs/all`, ...), captured the same way
around an action that changes nothing else, and its tree carries `/opt/retropie/lib` (the shell
libraries runcommand sources). It is arch `all`.

## The install test

After `collect`, [`install-test.sh`](../emulators/build/install-test.sh) installs every package of
the set (the set entry, or this run's `emulators-set` artifact) with apt in a fresh Raspberry Pi OS
container made from the pinned Debian trixie (`release/tools.Dockerfile`'s `ARG TRIXIE`), as a
cabinet would, and checks: every
required package installed (apt resolved each `Depends`), every ELF file under `/opt/retropie` finds
its libraries, `retroarch --version` runs, each core is in an `emulators.cfg`, `es_systems.cfg` lists
the nine required systems with ROM folders under `/home/arcade/RetroPie/roms`, the configuration is
`arcade`'s, a second `apply` changes nothing, removing `arcade-lr-fceumm` removes its emulator line
but not a changed file, and reinstalling restores it. It cannot show a frontend on a screen or a
game running: that is hardware's.

On a preview whose set is a complete cache entry, the passed test saves a proof whose key hashes
that exact set entry, every non-test file of `emulators/build` and `emulators/tools`,
`modules.json`, the trixie image, `emulators.yml` and the plan's code; the next preview with the same
set skips the test, and its summary names the proof. A release always runs it, and the schedule
runs it again twice a week against the live archives ([release.md#caches-and-proofs](release.md#caches-and-proofs)).

## Modules known to fail

None is known to fail yet: no arm64 build has run. What to expect:

- `lr-mupen64plus-next` is `optional`: its job may fail without failing the run, and the release
  then has no n64 core. RetroPie-Setup builds it with `platform=rpi5-mesa FORCE_GLES3=1` for the Pi 5,
  a combination the upstream Makefile has carried for a short time only.
- RetroPie-Setup has no official Pi 5 image, and its trixie support is recent. If a required module
  fails, record it here with the reason, and fix it in `emulators/` or move the module's pin (never by
  marking a required core optional without the owner's agreement).

## Checks

```bash
python3 -I -m unittest discover -s emulators/tests -v   # capture, the configuration tool, pins (CI: checks.yml)
python3 -I emulators/tools/pins.py check                # the inputs lock
shellcheck --external-sources emulators/build/*.sh      # CI: checks.yml's lint job
actionlint                                              # emulators.yml (CI: checks.yml)
emulators/build/build-module.sh --dry-run lr-fceumm out # the actions a build would run
```

Builds and the install test run only in `emulators.yml`; `release/tests/test_ci_plan.py` covers the
set's planning and the release fetch.
