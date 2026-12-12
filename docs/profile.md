# The profile

A profile is one cabinet's settings: which release to run, which systems, where its ROMs are and how
its controls differ from the defaults. It is a JSON file, kept outside this repository by the
cabinet's owner. The contract is [`schema/profile.schema.json`](../schema/profile.schema.json); this
page explains it. [`examples/profile.example.json`](../examples/profile.example.json) is a complete
example with generic values.

## Where the agent reads it

`/boot/firmware/arcade.conf` holds one line, `profile=<URL>`. The URL is `http://`, `https://` or
`file://`; the base image ships `profile=file:///boot/firmware/profile.json`. A profile that cannot
be fetched, is not JSON or does not validate is not applied: the agent keeps the last good profile
(`/var/lib/arcade-agent/`) and logs why.

The agent validates a profile against the schema of the release the profile names, as shipped in that
release's `arcade-defaults` at `/usr/share/arcade/profile.schema.json`. Before any release is installed
(first boot) it uses the copy bundled in the `arcade-agent` package.

Anything else that checks profiles (a profile kept in another repository, say) can take the same
schema from the release itself: every release publishes it as the asset `profile.schema.json`, with
its SHA-256 in the release's `SHA256SUMS` asset ([release assets](release.md#release-assets)). Pin
it by downloading both from `https://github.com/mcurcio/arcade/releases/download/<tag>/` and
checking with `sha256sum --check --ignore-missing SHA256SUMS`.

## Fields

| Field | Required | Meaning |
|---|---|---|
| `release` | yes | The GitHub release tag of mcurcio/arcade to run, exactly, such as `v1.4.0` (the pattern also admits a preview build's tag, `v0.1.0-pr.c<build id>` or the older `v0.1.0-pr.<PR>.<run>`, which is never published; previews are unordered among themselves). The agent installs that release and downgrades only to exactly it, so rolling back is naming the older tag. |
| `systems` | yes | The systems to install and show, from the ten keys in the [README](../README.md#systems). Each installs its cores; a system left out has its cores removed. |
| `mounts.roms` | yes | NFS share holding `<system>/` folders of ROMs. |
| `mounts.bios`, `mounts.saves`, `mounts.media` | no | NFS shares for BIOS files, saves and states, and scraped media. Absent, local folders are used. |
| `mounts.<name>.source` | yes | `host:/path`. |
| `mounts.<name>.options` | no | Mount options as in fstab (`ro,vers=4.2`). Absent, the agent's defaults. |
| `controls.wiring` | no | ControlBlock input to panel position, for inputs wired differently from the release's default. |
| `controls.hotkeys` | no | RetroArch hotkeys: `enable` plus actions, each a panel position. |
| `controls.systems.<system>` | no | A [button map](#button-maps) for every game of that system. |
| `controls.games."<system>/<rom stem>"` | no | A button map for one game, plus `core` to run it with a different core of its system. |
| `frontend.theme` | no | EmulationStation theme name. |
| `video.shader.<system>` | no | A shader preset name the release ships, or `none`. |
| `updates.window` | no | `HH:MM-HH:MM`, local time, for the nightly converge; may wrap past midnight. |

No other keys are allowed anywhere the schema says `additionalProperties: false`, which is every
object except the maps keyed by names.

## Controls

Controls resolve in three levels, each overriding the one before, and the release's defaults sit
under all three:

1. **Wiring**: which ControlBlock input is which panel position. Inputs are named
   `cb<board>.p<player>.<pin>` (board `cb1`, or `cb2` for a second stacked board); positions are
   `p<player>.<control>`. Controls are `up`, `down`, `left`, `right`, `b1` to `b8`, `start`, `coin`.
2. **Layout per system**: which panel position drives each RetroArch RetroPad button, for every game
   of that system.
3. **Per game**: the same for one game, plus its core.

Games are keyed `"<system>/<rom stem>"`: the system key, a slash, and the ROM's file name without
its extension (`arcade/sf2` for `roms/arcade/sf2.zip`). Never a path.

### Button maps

A button map (`controls.systems.<system>` or a game) has an optional `layout` and any of the
RetroPad buttons `a`, `b`, `x`, `y`, `l`, `r`, `l2`, `r2`, `l3`, `r3`, `select`, `start`, `up`,
`down`, `left`, `right`. Each button's value is a position on **player 1's** side (`p1.b1`); the agent
applies the same map to player 2 with `p2`. The agent starts from the named `layout` (or the
system's default layout), then sets each button named.

A game's `core` must be one of its system's cores; the schema checks this per system. The agent
writes it as runcommand's per-ROM emulator setting.

The agent renders these into RetroArch remap files, per core for a system and per game for a game.

## Release tags and package versions

| Release tag | Package version of `arcade` and its own packages |
|---|---|
| `v1.4.0` | `1.4.0` |
| `v0.1.0-pr.c0123456789ab` | `0.1.0~prc0123456789ab` (a preview build, never published; sorts below `0.1.0`) |
| `v0.1.0-pr.12.34` | `0.1.0~pr12.34` (the older preview form, before build ids; still accepted, since `v0.1.0-pr.1.6` was published) |

`-pr.` becomes `~pr`, so a preview sorts below the release it previews. A preview's suffix is `c` and
the 12 hex digits of its build id ([release.md#versions](release.md#versions)), so the same inputs
always carry the same version; the `c` keeps the identifier alphanumeric. Previews are unordered
among themselves, which does no harm: the agent installs exactly the release the profile names.

## Paths on the cabinet

| Path | What | Owner |
|---|---|---|
| `/boot/firmware/arcade.conf` | `profile=<URL>` | image (default), the cabinet's owner |
| `/boot/firmware/profile.json` | The profile, for `file://` | the cabinet's owner |
| `/var/lib/arcade-agent/` | The last good profile and the agent's state | agent |
| `/usr/share/arcade/` | Release defaults: settings, wiring, layouts, hotkeys, shaders | platform (`arcade-defaults`) |
| `/usr/share/arcade/profile.schema.json` | This schema, as that release ships it | platform (`arcade-defaults`) |
| `/usr/share/arcade/layouts/<name>.json` | Named control layouts a button map's `layout` refers to | platform (`arcade-defaults`) |
| `/home/arcade/RetroPie/roms` | `mounts.roms` | agent |
| `/home/arcade/RetroPie/BIOS` | `mounts.bios` | agent |
| `/home/arcade/RetroPie/saves` | `mounts.saves` (RetroArch saves and states) | agent |
| `/home/arcade/RetroPie/media` | `mounts.media` | agent |

## The schema subset

The agent validates profiles with its own standard-library validator, so the schema uses only these
JSON Schema 2020-12 keywords, and `scripts/check-schema.py` fails on any other:

`$schema`, `$id`, `$ref` (local `#/$defs/<name>` only, possibly with sibling keywords, which apply as
well), `$defs`, `title`, `description`, `type`, `enum`, `pattern` (Python `re` syntax that is also
ECMA-262), `minItems`, `uniqueItems`, `items`, `properties`, `required`, `additionalProperties`
(`false` or a schema), `patternProperties`, `propertyNames`.

`additionalProperties` applies to keys matched by neither the same object's `properties` nor its
`patternProperties`.

## Changing the profile contract

A change to the schema changes this page, the example and `schema/tests/` in the same commit; run
`python3 scripts/check-schema.py`. A new release's schema must accept every profile the previous
release accepted, unless the release is a major version.
