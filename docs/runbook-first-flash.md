# Runbook: the first flash

A step-by-step test of a release on a real cabinet: a Raspberry Pi 5 with a petrockblog
ControlBlock, an SD card, a screen on HDMI, the network and an NFS share holding ROMs. It ends in a
pass/fail checklist and a list of what to report back. Every value below is a placeholder: replace
`nas.example`, `/srv/roms`, `admin`, the key and the Wi-Fi name with the cabinet's own, on the card,
never in this repository.

What this test is for: the parts that CI cannot prove without hardware
([what CI proves](#what-ci-already-proved), [unproven premises](#known-gaps-and-unproven-premises)).
How each part works is in its own page; this runbook only points at them.

## What you need

- A Raspberry Pi 5, its own USB-C supply (5 V, 5 A, the official one), a ControlBlock with the panel
  wired, an HDMI screen on HDMI0 (the port next to the USB-C socket).
- An SD card of 16 GB or more and a card reader. Everything on the card is erased.
- Wired Ethernet with DHCP (simplest), or a Wi-Fi network's name and passphrase.
- A computer with `sha256sum` (or `shasum -a 256` on macOS), `xz`, an SSH key pair, and either
  Raspberry Pi Imager or `dd`.
- An NFS share the cabinet can reach, holding one folder per system, named by the system keys
  ([the README's systems](../README.md#systems)): `arcade/`, `nes/`, `snes/`, `megadrive/`, `gb/`,
  `gba/`, `psx/`, `pcengine/`, `atari2600/`, and `n64/` if you test it. A few ROMs per system are
  enough. Optionally a BIOS share (PlayStation BIOS files, for example). The export must allow the
  cabinet's address; read-only is right for ROMs and BIOS.

## 1. Pick the release and download it

Every merge to `main` that calls for a release publishes one, tagged `vX.Y.Z`, signed with the
stable key and never deleted ([publishing](release.md#publishing)); until `1.0.0` GitHub shows each
as a prerelease. Use the newest: open the repository's Releases page (or
`gh api repos/mcurcio/arcade/releases --jq '[.[] | select(.tag_name | test("^v[0-9]+\\.[0-9]+\\.[0-9]+$"))][0].tag_name'`)
and note its exact tag. Call it `<tag>` below, and `<version>` the tag without its `v` (`v0.1.0`
gives `0.1.0`). Tags with a `-pr.` suffix are preview builds signed with one-off keys: do not flash
them.

From that release download two assets:

- `arcade-base-<version>.img.xz` (about 180 MB)
- `arcade-base-<version>.img.xz.sha256`

```bash
gh release download <tag> -R mcurcio/arcade -p 'arcade-base-*'   # or the Releases page in a browser
sha256sum -c arcade-base-<version>.img.xz.sha256                # macOS: shasum -a 256 -c ...
```

It must print `arcade-base-<version>.img.xz: OK`. Anything else: download again; do not flash.

A pull request's pipeline run also builds an image (its `image` artifact), but it is useless on a
cabinet: the agent installs everything else from a published release's apt repository, and a pull
request publishes none. Flash only a release's image.

## 2. Flash the card

**Raspberry Pi Imager**: "Choose OS", then "Use custom", and pick the `.img.xz`; choose the card;
when it offers OS customisation, choose **No** and set the card up by hand (step 3). Imager writes its
customisation one of two ways depending on the image, cloud-init files or a `firstrun.sh` script run
from `cmdline.txt`; for a custom image it cannot tell which this image wants, and only the cloud-init
files work here. Whether a given Imager version writes the right ones for this image has not been
tried, and its `rpi:` keys (interfaces, USB gadget mode) are ignored by this image's cloud-init
([first boot](image.md#first-boot)). If you did let it customise, check the boot partition
afterwards: `cmdline.txt` must not mention `firstrun.sh`, and the `user-data` it wrote must look
like the one below.

**dd** (Linux; on macOS use `/dev/rdiskN` after `diskutil unmountDisk`): find the card with `lsblk`,
then

```bash
xzcat arcade-base-<version>.img.xz | sudo dd of=/dev/<card> bs=4M conv=fsync status=progress
```

Writing the whole device, not a partition (`/dev/sdX`, not `/dev/sdX1`). Then unplug the card and
plug it back in: its first partition, `bootfs`, a FAT volume, appears on any computer.

## 3. Set up the boot partition

The image ships these files on the boot partition, each with comments saying what it is for
([the boot partition](image.md#the-boot-partition)). Edit them with a plain text editor.

### user-data: the admin login

Without it nobody can log in ([first boot](image.md#first-boot)). Make a password hash:

```bash
openssl passwd -6          # Linux; asks for the password twice, prints $6$...
# macOS's LibreSSL may lack -6: use Homebrew's openssl, or
docker run --rm -it debian:trixie openssl passwd -6
```

Replace the whole file with this (YAML: spaces, no tabs), filled in:

```yaml
#cloud-config
hostname: arcade
timezone: Etc/UTC
users:
  - name: admin
    groups: [adm, sudo, video, input, render, plugdev, netdev]
    shell: /bin/bash
    sudo: "ALL=(ALL) NOPASSWD:ALL"
    lock_passwd: false
    passwd: "$6$REPLACE-with-the-hash"
    ssh_authorized_keys:
      - "ssh-ed25519 AAAA...REPLACE admin@example"
ssh_pwauth: false
```

`timezone` takes a tz name (`America/New_York`); it decides when the nightly update window falls. The
password is for the console; SSH takes only the key while `ssh_pwauth` is `false`. Do not name the
admin `arcade`: that is the frontend's account, which the image already has.

### network-config: only for Wi-Fi

Wired Ethernet with DHCP needs nothing: leave the file as shipped. For Wi-Fi, replace it with:

```yaml
network:
  version: 2
  wifis:
    wlan0:
      dhcp4: true
      optional: true
      regulatory-domain: US
      access-points:
        "example-ssid":
          password: "example-passphrase"
```

`regulatory-domain` is your country's two-letter code. For the first test, wired is better: one
thing fewer that can fail.

### meta-data

Leave it. Change `instance-id` (to `arcade-2`, and so on) only to make cloud-init apply an edited
`user-data` or `network-config` to a card that has already booted.

### arcade.conf

Leave it: `profile=file:///boot/firmware/profile.json` reads the profile from this partition
([where the agent reads it](profile.md#where-the-agent-reads-it)).

### profile.json: what the cabinet runs

Copy `profile.json.example` (already on the partition, and already naming this image's own tag) to
`profile.json`, or write it from this start, a trimmed
[`examples/profile.example.json`](../examples/profile.example.json):

```json
{
  "release": "<tag>",
  "systems": ["arcade", "nes", "snes", "megadrive", "gb", "gba", "psx", "pcengine", "atari2600"],
  "mounts": {
    "roms": { "source": "nas.example:/srv/roms", "options": "ro,vers=4.2" },
    "bios": { "source": "nas.example:/srv/roms/bios", "options": "ro,vers=4.2" }
  },
  "updates": { "window": "03:00-05:00" }
}
```

Fill in:

| Placeholder | What |
|---|---|
| `<tag>` | The exact tag you downloaded, `vX.Y.Z`. `profile.json.example` already names it. A later release works too: the image trusts the stable key every release is signed with. |
| `systems` | The systems to install. Add `"n64"` to test the optional Nintendo 64 core. |
| `nas.example:/srv/roms` | The NFS server and export holding the per-system folders. A server name must resolve on the cabinet's network, else use its address. |
| `options` | fstab options; drop `vers=4.2` for an NFSv3-only server. |
| `bios` | The BIOS share, or remove the entry (a local folder is used). |

For the first test leave out `saves`, `media` and `controls`: local folders and the release's
default controls are what is being tested. Add them later ([the profile](profile.md#fields)); a
`saves` share must be writable by uid 1000 (the `arcade` user).

Check the profile before it goes on the card, from a clone of this repository (no root needed):

```bash
python3 -I -c 'import sys; sys.path.insert(0, "agent"); from arcade_agent.cli import main; sys.exit(main())' \
  check-profile /path/to/profile.json
```

It prints `ok: release ..., systems ...` or one line per error.

Eject the card properly before removing it.

## 4. First boot

Power: **feed the Pi 5 from its own USB-C supply**, not through the ControlBlock. Reports say a
Pi 5 does not start reliably through the board, and fed through the header it cannot learn its
supply's rating ([ControlBlock facts](platform.md#controlblock-facts)). The power switch's shutdown
signal still goes through the board; with the Pi powered directly, the board cannot cut the Pi's
power after shutdown, which is expected in this test.

Plug in the network and the screen, insert the card, power on. What should happen, with rough
times (estimates, never measured on this image; a slow card or network takes longer):

| When | What | Where to see it |
|---|---|---|
| 0 to 1 min | Firmware, kernel, then the root partition grows to the card's size | screen: boot messages; `systemctl status arcade-growfs` |
| about 1 min | cloud-init creates the admin, sets hostname, time zone, network; SSH host keys are made | `cloud-init status --long` says `done` |
| about 1 min | tty1 shows "ARCADE / Setting up this cabinet." | the screen |
| 30 s after boot | the agent's first converge starts: apt source, `apt-get update`, install of `arcade` and the cores (about 80 MB from GitHub, plus their Debian dependencies), settings, mounts | `journalctl -fu arcade-agent` |
| 3 to 10 min after boot | the converge ends: one JSON result line with `"result":"applied"` and `"reboot":"scheduled"`; the "Setting up" message disappears | `journalctl -u arcade-agent -o cat` |
| one minute later | the cabinet reboots by itself, so the ControlBlock's SPI setting takes effect ([rebooting for a package](agent.md#rebooting-for-a-package)) | the screen goes dark and boots again |
| about 1 min after the reboot | the ControlBlock driver runs, the shares are mounted, EmulationStation appears on the screen with the systems that have ROMs; the agent converges again 30 s after boot and changes nothing (`"result":"unchanged"`) | the screen; the commands below |

If the screen sits at "Setting up" for more than 15 minutes, log in and read the agent's journal.
A failed converge retries itself after 2 minutes, then less often ([the units](agent.md#the-units)).

## 5. Watch it

Find the cabinet's address in the router's DHCP leases (the hostname is `arcade` unless `user-data`
says otherwise; the image has no mDNS, so `arcade.local` may not resolve). Then:

```bash
ssh admin@<cabinet address>

journalctl -fu arcade-agent                       # the converge as it runs
journalctl -u arcade-agent -o cat | grep '^{'     # just the result lines
cat /var/lib/arcade-agent/last-result.json        # the last result
cloud-init status --long                          # user-data and network-config applied?
systemctl list-timers 'arcade*'                   # boot timer and nightly window
systemctl --failed                                # anything failed
findmnt -t nfs,nfs4                               # the shares under /home/arcade/RetroPie
systemctl status arcade-frontend                  # EmulationStation on tty1
journalctl -b -u arcade-frontend                  # its log, if the screen stays black
dpkg -l 'arcade*'                                 # installed versions: the release's <version>, or +arcade<N>
cat /boot/firmware/arcade.txt                     # dtparam=spi=on after the first converge
```

The result line ([format](agent.md#the-reconcile-loop)): `result` must be `applied` (first run) or
`unchanged` (later runs), `errors` empty, `profile` `fetched`. `failed` with an `apt` error naming
the release URL usually means the tag in `profile.json` is wrong or its prerelease was deleted.

If the automatic reboot does not come within two minutes of `"reboot":"scheduled"`, note it (that
path, `systemctl reboot --when=+1min`, has never run) and reboot by hand: `sudo reboot`.

## 6. Check the ControlBlock

After the reboot that followed the first converge:

```bash
systemctl status arcade-controlblock      # active (running); not restarting every 10 s
journalctl -b -u arcade-controlblock      # waiting for /dev/spidev0.0 means SPI is not on
ls -l /dev/spidev0.0 /dev/gpiochip0 /dev/uinput
cat /tmp/controlblock.log                 # the driver's own log
grep -A4 'ControlBlock' /proc/bus/input/devices   # two "ControlBlock Arcade Gamepad" devices
uname -r; apt-cache policy linux-image-rpi-2712   # the kernel running, and the pinned one
```

Then test each input. `evtest` shows key codes, `jstest` the button numbers RetroArch and
EmulationStation use; install them for the test (they come from Debian, not from arcade):

```bash
sudo apt-get install -y evtest joystick
sudo evtest                    # pick player 1's "ControlBlock Arcade Gamepad" (the first of the two listed)
jstest /dev/input/js0          # player 1; js1 is player 2 (if no js device: sudo modprobe joydev)
```

Press every control on player 1's side, one at a time, and write down what each reports. The
release expects ([how the gamepad is numbered](platform.md#how-the-gamepad-is-numbered)):

| Panel position | Wired to ControlBlock input | evtest | jstest |
|---|---|---|---|
| b1 (top row, first) | SW1 | `BTN_A` | button 0 |
| b2 | SW2 | `BTN_B` | button 1 |
| b3 | SW3 | `BTN_C` | button 2 |
| b4 (bottom row, first) | SW4 | `BTN_X` | button 3 |
| b5 | SW5 | `BTN_Y` | button 4 |
| b6 | SW6 | `BTN_Z` | button 5 |
| b7 (top row, fourth) | SW7 | `BTN_TL` | button 6 |
| b8 (bottom row, fourth) | SW8 | `BTN_TR` | button 7 |
| coin | coin | `BTN_SELECT` | button 10 |
| start | start | `BTN_START` | button 11 |
| stick up / down | | `ABS_Y` 0 / 4 (rest 2) | axis 1 − / + |
| stick left / right | | `ABS_X` 0 / 4 (rest 2) | axis 0 − / + |

The panel positions are laid out as in [the panel](platform.md#the-panel). Where the cabinet differs
(a button wired to another input), that is not a fault: note which physical button reported which
code, and the fix is a `controls.wiring` entry in the profile. Repeat for player 2.

Then in EmulationStation: the stick moves through the systems, b1 opens, b2 goes back. In a game:
the buttons do what the system's layout says ([the release's layouts](platform.md#the-releases-layouts)),
and the hotkeys work: hold coin and press start to quit the game, coin and b3 for RetroArch's menu.

Last, the power switch: with no game running, switch it off. The cabinet must shut down cleanly
(the screen goes dark after the shutdown messages). Switch it on again (with the Pi powered
directly, unplug and replug its supply if it does not start).

## Pass/fail checklist

Mirrors the goal: flash a release's image, inject user, password, network and SSH key, boot, converge
from the profile, and play the systems from NFS.

| # | Check | Pass when |
|---|---|---|
| 1 | Download | `sha256sum -c` prints OK |
| 2 | Flash | The card shows `bootfs` with `user-data`, `network-config`, `meta-data`, `arcade.conf`, `profile.json.example` |
| 3 | Boot | The Pi boots from the card to the "Setting up" message |
| 4 | Root grown | `df -h /` shows about the card's size |
| 5 | Admin login | SSH with the key works; the console takes the password; `sudo -v` works |
| 6 | Network | Wired, or Wi-Fi from `network-config`, has an address |
| 7 | Converge | A result line with `"result":"applied"`, `"profile":"fetched"`, `"errors":[]` |
| 8 | Packages | `dpkg -l 'arcade*'` lists `arcade`, the platform and one `arcade-lr-*` per core of each listed system, all `ii` |
| 9 | Automatic reboot | The cabinet reboots by itself after the first converge |
| 10 | ControlBlock driver | `arcade-controlblock` running after the reboot; two gamepads in `/proc/bus/input/devices` |
| 11 | Inputs | Every control on both sides reports in `evtest`/`jstest`, and the mapping is as the table above or noted |
| 12 | Mounts | `findmnt` shows the ROM (and BIOS) share at `/home/arcade/RetroPie/roms` (and `BIOS`) |
| 13 | Frontend | EmulationStation on the screen without a keyboard prompt, theme carbon-2021, every system with ROMs listed |
| 14 | Games | At least one game per listed system starts, plays at full speed with sound, and exits with coin+start |
| 15 | Second converge | After the reboot, the result is `unchanged`; `systemctl list-timers` shows the nightly run inside the window |
| 16 | Power switch | Switching off shuts the cabinet down cleanly |

## Known gaps and unproven premises

Nothing below has run on hardware; each is a reason a check above may fail
([decision 0001](decisions/0001-arcade-architecture.md#premises-still-to-prove-on-hardware)):

- **The image has never booted on a Raspberry Pi.** CI boots its root file system in a virtual
  machine under a Debian kernel ([the boot test](image.md#the-boot-test)): cloud-init's seed,
  wired DHCP, the SSH login, `arcade-growfs` and the agent's start are proven there, but not the
  Pi's firmware, kernel, `config.txt` or Wi-Fi.
- **The ControlBlock driver on the Pi 5** with the pinned kernel (`1:6.18.65-1+rpt1`,
  [the kernel pin](platform.md#the-kernel-pin)): reports say kernel 6.6 broke it; this build has not
  been tried with the board. Same for the gamepads' names and numbering, and the power switch on
  GPIO 17 and 18.
- **Powering through the ControlBlock** is not tested on purpose; `usb_max_current_enable=1` is set
  regardless.
- **Timers and retries**: the boot timer firing 30 s after boot, `Restart=` retries, and the
  automatic reboot (`systemctl reboot --when=+1min`, which systemd 254 and later supports and trixie
  ships 257, but which has never been run).
- **EmulationStation on KMS/DRM on tty1** from a systemd unit, and RetroArch's `gl` driver with the
  crt-pi shader at full speed at the screen's resolution.
- **RetroArch reading arcade's base settings** through the include at the top of its config (proven
  as a file, not as RetroArch's behaviour on the device).
- **Each core's button order** against the layouts: taken from the cores' documentation, not played.
- **Arcade games' core**: RetroPie sets no default emulator for `arcade` (FinalBurn Neo and
  MAME 2003-Plus both register), so runcommand may ask on the first arcade launch
  ([emulators](emulators.md#configuration-on-the-cabinet)); whether its menu works from the panel is
  unknown. A per-game `core` in the profile avoids the question for that game.
- **The inhibitor lock** holding the power switch's shutdown while the agent converges.
- **n64** is optional; the core was built, never played.

## What CI already proved

On the pipeline run that published the release: every package builds for arm64 trixie and passes
lintian; the release installs as a cabinet would (`arcade` and eleven cores in one apt transaction
on arm64 trixie with Raspberry Pi's archive): every package configured, the `arcade` user owning the
RetroPie configuration, the frontend, ControlBlock, dpkg-repair units and both agent timers
enabled, `es_systems.cfg` listing the nine required systems, the RetroArch include first, the units
passing `systemd-analyze verify`, and the installed agent validating and rendering the example
profile ([the install check](release.md#the-install-check)); the image's partitions, boot files,
users and keyring ([the smoke check](image.md#what-the-smoke-check-proves)); the image's first
boot in a virtual machine with this runbook's defaults: its `user-data` (login with the key, the
password hash, sudo, the hostname resolving), the shipped `network-config` giving wired DHCP through
NetworkManager, cloud-init done without errors, no failed unit but the Pi-only `rpi-eeprom-update`
and no service restarting but the agent, the root grown, and the agent reading and validating
`profile.json` from the boot partition through the shipped `arcade.conf`, with its apt source well
formed and its keyring present (apt failing only at name resolution, since the VM has no network;
no package installed there) ([the boot test](image.md#the-boot-test)); and the published
repository read back from its release URL as apt reads it ([verifying a release](release.md#verifying-a-release)).

## What to report back

- The tag flashed, and how (Imager with or without customisation, or `dd`).
- The checklist: pass or fail per number, with the time each stage took (first boot to the
  converge's result line; the reboot; the second boot to EmulationStation).
- Collected from the cabinet, with addresses and names removed:

  ```bash
  journalctl -b -1 -u arcade-agent -o cat > agent-first-boot.txt    # the boot before the reboot
  journalctl -b -u arcade-agent -u arcade-controlblock -u arcade-frontend > after-reboot.txt
  cat /var/lib/arcade-agent/last-result.json
  cloud-init status --long; systemctl --failed
  dpkg -l 'arcade*'; uname -r
  grep -A4 'ControlBlock' /proc/bus/input/devices; cat /tmp/controlblock.log
  ```

- The input table filled in: for each physical button on both sides, what `evtest` reported.
- Which games did not start, ran slowly, had no sound, or had buttons in the wrong places (system
  and ROM name, and which button did what).
- Anything on the screen that needed a keyboard.
