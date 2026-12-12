# The base image

The base image is L0 ([architecture](architecture.md#the-layers)): what is flashed to a cabinet's SD
card, once. It holds Raspberry Pi OS (trixie) Lite for arm64, SSH, the NFS client, cloud-init and
`arcade-agent`, and nothing of a release besides the agent and the release repository's public
key; everything else arrives through apt when the agent converges. It is built with Raspberry Pi's
[rpi-image-gen](https://github.com/raspberrypi/rpi-image-gen) from `image/`, by
`.github/workflows/image.yml` on an arm64 runner.

## Flashing a cabinet

1. Download `arcade-base-<version>.img.xz` and its `.sha256` from a release (or a pull request's
   prerelease), and check it: `sha256sum -c arcade-base-<version>.img.xz.sha256`.
2. Write it to the SD card with Raspberry Pi Imager ("Use custom"; answer **No** to OS
   customisation) or `xzcat arcade-base-<version>.img.xz | sudo dd of=/dev/<card> bs=4M conv=fsync`.
3. Before the first boot, set the boot partition up (it is FAT, readable on any computer):
   - `user-data`: the admin account (name, password hash, SSH key), hostname, time zone: uncomment
     the example it carries ([the runbook](runbook-first-flash.md#user-data-the-admin-login)).
   - `network-config`: only for Wi-Fi or a fixed address; wired Ethernet with DHCP needs nothing.
   - `profile.json`: the cabinet's profile ([the profile](profile.md)), for the default
     `arcade.conf`; `profile.json.example` is a start and already names the image's own release.
     Or point `arcade.conf` at an `http(s)://` URL. Flash only a published release's image: a pull
     request's build trusts a one-off key and its tag has no apt repository
     ([the pipeline](release.md#the-pipeline)).
4. Boot it with the network connected: first boot converges from the profile.

## The boot partition

What the image ships on `/boot/firmware`, from `image/boot-templates/` and
`image/layer/arcade-base.d/`:

| File | As shipped | Who changes it |
|---|---|---|
| `user-data` | `#cloud-config` and comments only, with an example between `# BEGIN example` and `# END example` | the cabinet's owner |
| `network-config` | comments only, with a netplan v2 example (Ethernet and Wi-Fi) | the cabinet's owner |
| `meta-data` | `dsmode: local`, `instance-id: arcade` | the owner, to make cloud-init run again ([first boot](#first-boot)) |
| `arcade.conf` | `profile=file:///boot/firmware/profile.json` | the owner ([where the agent reads it](profile.md#where-the-agent-reads-it)) |
| `profile.json.example` | a minimal profile with generic values, naming this image's own release (the layer writes the tag at build time) | nobody; copy it to `profile.json` |
| `config.txt` | rpi-image-gen's Raspberry Pi 5 settings, ending in `include arcade.txt` | nobody: settings go in `arcade.txt` |
| `arcade.txt` | empty | `arcade-controlblock` (L1), which owns it once installed |
| `cmdline.txt`, kernel, device trees, firmware | Raspberry Pi's | their packages |

`config.txt`'s `include arcade.txt` comes from the layer's `config.txt.d/90-arcade` fragment, which
rpi-image-gen's `rpi-boot-firmware` layer appends after every other fragment, under `[all]`, so
what `arcade.txt` sets applies on every board and overrides the defaults above it.

## First boot

cloud-init reads its NoCloud seed (`user-data`, `network-config`, `meta-data`) from the boot
partition, the way Raspberry Pi OS (trixie) and Raspberry Pi Imager do it: the image installs
Raspberry Pi's own `rpi-cloud-init-mods` package from `archive.raspberrypi.com`, whose
`/etc/cloud/cloud.cfg.d/99_raspberry-pi.cfg` sets `datasource_list: [ NoCloud, None ]` with
`seedfrom: file:///boot/firmware`, whose `/usr/lib/netplan/00-network-manager-all.yaml` makes
NetworkManager render netplan, and which orders cloud-init after `/boot/firmware` is mounted.
Raspberry Pi's `cloud-init` package names the distro `raspberry-pi-os`, with default user `pi`
(locked). The image uses cloud-init's Debian distro class instead:
`/etc/cloud/cloud.cfg.d/99_zz-arcade.cfg` (from `image/files/99_zz-arcade.cfg`) sets
`system_info: distro: debian`. cloud-init merges `cloud.cfg.d` in name order, a later file winning,
so the name sorts after `99_raspberry-pi.cfg`, and the smoke check fails if any file after it sets
the distro. Raspberry Pi's class does not create the first user it is given: it renames the image's
uid-1000 account to it with `userconf-pi`'s `userconf`, and that account is the frontend's
`arcade`, which must keep its name. Debian's class creates users with `useradd`; Raspberry Pi's
datasource, default user and network renderers stay. What the Debian class changes, accepted:

- **Wired DHCP comes from cloud-init.** The Debian class ignores `disable_fallback_netcfg`, so when
  `network-config` sets nothing cloud-init writes its fallback netplan configuration (DHCP on the
  first wired interface), which NetworkManager renders. [The boot test](#the-boot-test) boots
  exactly that.
- **The hostname goes into `/etc/hosts`.** The same file sets `manage_etc_hosts: localhost`, so
  cloud-init adds `user-data`'s hostname on `127.0.1.1` and leaves the rest of the file alone;
  Debian's class does not add it otherwise, and the cabinet could not resolve its own name.
- **Raspberry Pi Imager's `rpi:` keys are ignored** (`interfaces`, USB gadget mode): their module,
  `cc_raspberry_pi`, runs only under Raspberry Pi's class. Write `user-data` by hand, as
  [the runbook](runbook-first-flash.md#2-flash-the-card) says, and answer No to Imager's OS
  customisation.

On first boot (steps 1 to 3 do not wait for each other):

1. `arcade-growfs.service` grows the root partition to the end of the card and the ext4 filesystem
   into it (online, with `growpart` and `resize2fs`), then leaves a stamp in
   `/var/lib/arcade-growfs/` so it never runs again. A failure leaves no stamp and is retried on the
   next boot. It runs before `arcade-agent.service`, which needs the room.
2. `ssh-hostkeys-generate.service` (rpi-image-gen's) makes this cabinet's SSH host keys; the image
   carries none.
3. cloud-init applies `user-data` and `network-config`: users, passwords, SSH keys, hostname, time
   zone, Wi-Fi.
4. NetworkManager brings the network up (wired DHCP when `network-config` sets nothing).
5. `arcade-agent` converges from the profile `arcade.conf` names
   ([boot and converge](architecture.md#boot-and-converge)).

cloud-init runs its once-per-instance modules only for a new `instance-id`. To apply an edited
`user-data` or `network-config` to a cabinet that has booted, change `instance-id` in `meta-data`
too (for example to `arcade-2`).

**With no user-data** (the templates as shipped, or a `user-data` without `users:`), cloud-init
creates the default user `pi` with a locked password and no SSH key, so nobody can log in, on the
console or over SSH; no other account has a password either. The cabinet still converges: the agent
needs no login. To get an admin login, write `user-data` and change `instance-id`, or reflash.

## Users

| Account | Made by | Password | SSH | sudo |
|---|---|---|---|---|
| the admin (`user-data`'s `users:`) | cloud-init, on first boot | what `user-data` sets | its keys; password login as `ssh_pwauth` says | what `user-data` sets |
| `pi` (only without `users:` in `user-data`) | cloud-init, on first boot | locked | none | yes, but unusable without a login |
| `arcade`, uid 1000, home `/home/arcade` | the image | none (locked) | no keys | no |
| `root` | Debian | locked (`*`) | none | |

`arcade` is the frontend's user ([on the cabinet](architecture.md#on-the-cabinet)): L1's frontend
unit runs as it, and the agent mounts the NFS shares under `/home/arcade/RetroPie/`. It is in the
`audio`, `video`, `input`, `render`, `plugdev`, `games` and `gpio` groups. Packages must not create
it again. It is made by rpi-image-gen's `device-user-admin` layer, which always creates `user1`;
making `user1` the frontend's user means the image has no login account of its own. That layer
purges `sudo` when `user1` gets no sudo, and the admin account cloud-init creates needs it, so the
config grants `arcade` sudo and the `arcade-base` layer takes the grant back (the sudoers drop-in
and the `sudo` group membership); the smoke check proves it is gone.

## What is in the image

`image/config/arcade-base.yaml` chooses rpi-image-gen's layers; the two layers in `image/layer/` are
arcade's:

| Layer | Holds |
|---|---|
| `rpi5`, `image-rpios` (rpi-image-gen) | The Raspberry Pi 5 kernel and firmware; an MBR disk with a 512 MB FAT boot partition and an ext4 root, root and boot named by PARTUUID as on Raspberry Pi OS |
| `arcade-os` | rpi-image-gen's `trixie-minbase` (Debian trixie arm64 with armhf multiarch, Raspberry Pi's archive, raspi-config, SSH server, timesyncd, Wi-Fi regulatory database) with NetworkManager and wpasupplicant instead of systemd-networkd and iwd, plus `cloud-init`, `rpi-cloud-init-mods`, `cloud-guest-utils` (growpart), `nfs-common`, `sudo` and `python3` |
| `arcade-base` | `arcade-agent` from the `debs-agent` artifact (with its dependencies from Debian), `/usr/share/keyrings/arcade-archive-keyring.gpg`, the key it is given ([CI](#ci)), the boot partition files above, cloud-init's Debian distro class ([first boot](#first-boot)), `arcade-growfs`, the frontend user's sudo grant taken back |

Settings that are rpi-image-gen's defaults: hostname `arcade` (set here), locale `en_GB.UTF-8`,
keyboard `gb`, time zone `Europe/London`, Wi-Fi country `00` (world). `user-data` changes the time
zone and locale (`timezone:`, `locale:`), `network-config` the Wi-Fi country
(`regulatory-domain:`). Debian and Raspberry Pi packages come from their live archives, as on
Raspberry Pi OS, so two builds of one commit can differ in OS package versions; the image carries
no apt source for arcade's own repository (the agent writes it).

## Building it

The image builds on arm64 Linux only (rpi-image-gen builds natively); CI uses `ubuntu-24.04-arm`.

```bash
image/build.sh --install-deps --release v0.1.0 \
  --agent-deb arcade-agent_0.1.0_all.deb --keyring arcade-archive-keyring.gpg --out out
sudo image/inspect.sh out/arcade-base-0.1.0.img arcade-archive-keyring.gpg v0.1.0
```

`build.sh` clones rpi-image-gen at the commit it pins, runs `install_deps.sh` (with
`--install-deps`) and builds with `-S image -c arcade-base.yaml`, passing the agent package and the
key as `IGconf_arcade_agent_deb` and `IGconf_arcade_keyring`; it copies the raw image to
`<out>/arcade-base-<version>.img`, where `<version>` is the release tag without its `v`. The
workflow then runs the smoke check and compresses the image with xz.

Locally, without arm64, the checks are:

```bash
python3 -m unittest discover -s image/tests       # imagecheck.py, the boot templates, the boot test's logic
shellcheck image/*.sh image/files/*.sh image/tests/boot/init
```

## CI

`.github/workflows/image.yml` is `workflow_call`ed by `pipeline.yml` in one of two modes, with
`flavor` and `version` (the release tag, with or without its `v`):

| Mode | Flavor | Agent package | Key baked in | Then |
|---|---|---|---|---|
| `build` | release | the run's `debs-agent` | the committed stable key, `release/keys/arcade-archive-keyring.asc` ([release.md#signing](release.md#signing)) | the smoke check with that key's fingerprint, `xz -T0 -6`, the artifact `image` (`arcade-base-<version>.img.xz` and its `.sha256`) |
| `build` | preview | its cache entry, by exact key | a placeholder key whose private half is thrown away at once | the smoke check, `xz -T0 -1`, saved as a cache entry (the image, its `.sha256` and the smoke log); never uploaded |
| `trust` | preview | | the run's own key, from `apt-pubkey-preview` | the cached image restored, [`trust-keyring.sh`](../image/trust-keyring.sh) writing the run's key over the placeholder in the root partition, the smoke check again; the summary prints its SHA-256 |
| `boot` | release or preview | | | [the boot test](#the-boot-test) of the `image` artifact (a release) or of the preview's cache entry; a preview then saves a proof for that exact entry |

A release's image needs only the agent package, not the repository job, since its key is committed.
The boot test needs only the image: it runs beside the repository job, and a preview boots the
cached image from before `trust`, with its placeholder key. The test checks that the keyring is
there, not which key it holds, and the trusted image is a test artifact, printed and never released.
A preview's key is made by the job that signs ([release.md#signing](release.md#signing)), so its
image is built and cached without it, and `trust` (after the repository job) makes it trust exactly
its own run's key. The `build` job runs for a preview only when no entry holds an image of the same
agent entry, tag, `image/` files, schema, runner, xz level, workflow and plan code
([release.md#caches-and-proofs](release.md#caches-and-proofs)). By hand (`workflow_dispatch`) it
builds a release image from the `debs-agent` of the run `artifacts-run-id` names.

Debian and Raspberry Pi packages come from their live archives, so a cached preview image holds the
archives of the day it was built; a release and the twice-weekly schedule always build afresh.

## What the smoke check proves

`image/inspect.sh` copies the built image's boot partition out with mtools, mounts its root partition
read-only through a loop device at the partition's offset, and runs `imagecheck.py check`, which
fails naming every rule the image breaks:

- an MBR table with two partitions: 1 FAT32 (type `c`) and bootable, 2 Linux (`83`);
- the boot partition holds the Raspberry Pi 5 kernel (`kernel_2712.img`), its device tree and
  `cmdline.txt`, whose one `root=` is `PARTUUID=<the MBR's disk id>-02`, with `rootwait` and no
  `init=`; `config.txt` includes `arcade.txt` for every board; `arcade.txt` is empty;
  `arcade.conf` is exactly the default line; `user-data` starts with `#cloud-config` and, like
  `network-config`, sets nothing; there is no `profile.json`; `profile.json.example` names the
  image's own release;
- installed: `cloud-init`, `rpi-cloud-init-mods`, `cloud-guest-utils`, `openssh-server`,
  `nfs-common`, `network-manager`, `sudo`, `python3`, `linux-image-rpi-2712`, `raspi-firmware`, and
  `arcade-agent` at exactly the release's Debian version
  ([release tags and package versions](profile.md#release-tags-and-package-versions)); each
  installed `linux-image-<version>-rpi-2712` has a non-empty `modules.dep`;
- cloud-init's datasource is `[ NoCloud, None ]` seeded from `file:///boot/firmware`, arcade's
  `cloud.cfg.d` file sets the Debian distro class and no file after it sets another, it is not
  disabled and its units are enabled; NetworkManager, the SSH server and `arcade-growfs` are enabled;
  no SSH host keys are baked in;
- no account has a password (every `/etc/shadow` field is `*`, `!`, `!!` or `!*`; an empty field
  fails), there is no login account besides `arcade`, `arcade`'s home is `/home/arcade`, it has no
  sudo and no SSH keys, and root has no SSH keys;
- the keyring is byte-for-byte the key it was given; no apt source names arcade's repository; the
  hostname is `arcade`;
- with a fourth argument, a fingerprint (`--expect-fingerprint`; a release passes the committed
  stable key's, [release.md#signing](release.md#signing)): the keyring holds exactly that one
  primary key, and no other file named `arcade*` sits in `/usr/share/keyrings`,
  `/etc/apt/trusted.gpg.d` or `/etc/apt/keyrings`. `imagecheck.py fingerprints <keyring>` prints a
  keyring's fingerprints as gpg does.

Then, in a chroot of the image, it validates the boot templates' examples with the image's own
tools: the `user-data` example with `cloud-init schema`, the `network-config` example with
`netplan generate` and NetworkManager as renderer (it must produce the Ethernet and the Wi-Fi
connections). The tests in `image/tests/` prove each rule of `imagecheck.py` against fake trees.

What it cannot prove: that the image boots and applies its seed; [the boot test](#the-boot-test)
does that in a virtual machine. Neither proves the Raspberry Pi firmware and kernel, Wi-Fi, or
`arcade-growfs` on a card: those need a Raspberry Pi 5
([decision 0001](decisions/0001-arcade-architecture.md)).

## The boot test

[`image/tests/boot/boottest.py`](../image/tests/boot/boottest.py) boots the built image in QEMU and
checks its first boot from the outside, the way an owner would after flashing it
([the runbook](runbook-first-flash.md)). CI runs it as `image.yml`'s `boot` mode on every image a
run builds or uses ([CI](#ci)); `ci` and a release's `publish` wait for it.

### How it boots

There is no Raspberry Pi 5 machine in QEMU, so the image boots on the generic `virt` machine. The
image's own kernel (`kernel_2712.img`) cannot boot there: its configuration has no
`CONFIG_PCI_HOST_GENERIC`, no `CONFIG_VIRTIO_PCI` and no `CONFIG_VIRTIO_MMIO`, so it finds no disk
on any device `virt` offers, and no ACPI either. The test therefore boots the image's root
partition under Debian trixie's own arm64 kernel, the `arm64-16k` flavour (the image's ext4 has
16 KiB blocks, which a 4 KiB-page kernel cannot mount), from
[`image/tests/boot/pins.json`](../image/tests/boot/pins.json): a snapshot.debian.org time, the
package's pool path and its SHA-256, checked before use, with Debian's `busybox-static` likewise.

From the kernel package the test builds a small initramfs ([`init`](../image/tests/boot/init)): it
loads the virtio disk and ext4 drivers, mounts the image's root partition read-only, puts that
kernel's modules on a RAM file system over `/usr/lib/modules` (the disk keeps the Raspberry Pi
kernel's, untouched), and hands over to the image's own `/sbin/init`. From there everything is the
image's: systemd, udev, the fstab, cloud-init, NetworkManager, the SSH server and `arcade-agent`.
QEMU runs with KVM where the host is arm64 and offers `/dev/kvm`, else emulating the CPU (TCG);
the summary says which. A boot under emulation takes about three minutes on four cores.

The disk is a copy of the image, decompressed and grown to 4 GiB, as a card bigger than the image
is. Before the boot the test writes onto its boot partition, with mtools, what
[the runbook](runbook-first-flash.md#2-flash-the-card) has an owner write, and leaves the rest as
shipped (`network-config` with nothing set, `arcade.conf` reading `file:///boot/firmware/profile.json`):

- `user-data`: [the runbook's](runbook-first-flash.md#user-data-the-admin-login), filled in with a
  user `tester`, a hostname, an `openssl passwd -6` hash of a random password and a fresh ed25519
  key, all made for the run and thrown away after it;
- `profile.json`: a minimal valid profile (one system, a generic share) naming the image's own
  release.

The VM's network is QEMU's user-mode network with `restrict=on`. Its DHCP server hands the guest
`10.0.2.15` and names a name server that `restrict=on` leaves unanswered; the guest reaches nothing
outside but one forward, SSH from the host to `10.0.2.15`.

### What it checks

Each wait is for an event, under one deadline (25 minutes from QEMU's start); the login gives up
five minutes after the serial console shows a login prompt, since by then the boot is done and a
failed login is a seed that was not applied:

| Check | How |
|---|---|
| The login | SSH as `tester` with the generated key, to the address DHCP gave; `id`, the hostname (which `/etc/hosts` resolves), passwordless `sudo`, and `/etc/shadow`'s hash equal to the generated one |
| The network | `ip addr` holds `10.0.2.15/24`, and NetworkManager's active wired connection is cloud-init's, rendered through netplan (`/run/NetworkManager/system-connections/netplan-*`) |
| cloud-init | `cloud-init status --wait`, then `status: done` with no errors and no recoverable errors but the allowed ones below; seeded from `/boot/firmware`; the frontend user still `arcade`, uid 1000, home `/home/arcade` |
| systemd | `systemctl is-system-running --wait`, and no failed unit but the allowed ones below; once the agent has run, no service restarted (`NRestarts`) and no unit stuck activating, but the allowed ones below |
| `arcade-growfs` | the root file system bigger than the flashed partition, and its stamp written |
| `arcade-agent` | both timers, the repair and the message units enabled; the boot timer's run ends with `/var/lib/arcade-agent/last-result.json`: the profile `fetched` from a `file` URL (the one written), validated by the `bundled` schema, the release the image's own, the apt source written for that release, and exactly one error, apt having no package index for it; the setup message still on tty1 |
| apt | `apt-get indextargets` lists the release's `Packages` index; the source's `Signed-By` keyring and `/etc/ssl/certs/ca-certificates.crt` are there; and `apt-get update` of the agent's source alone fails only at resolving `github.com`, never at a certificate, a signature or key (`NO_PUBKEY`, not signed, `Signed-By`) or the source's syntax |

The agent's run stops at apt by design: the release's repository is a GitHub release download URL
that the agent builds from the profile's tag ([packages](agent.md#packages)), the guest has no route
to it, and a preview's or an unpublished release's tag has no repository there anyway. The agent
keeps apt's output to itself (it is not in the journal), so the test runs the same `apt-get update`
again, on the agent's source alone, and reads why it failed: name resolution is the only failure
allowed. So the test proves the agent's start, its read and validation of the profile, and that its
apt source is well formed and signed by a keyring that is there; it does not prove an install. That
is a known limit: no package is fetched, verified against the key or installed in the VM;
installing a release is [the install check](release.md#the-install-check)'s.

Allowed, each because the VM is not a cabinet (`ALLOWED_FAILED_UNITS`, `ALLOWED_RESTARTING` and
`ALLOWED_CLOUD_INIT_WARNINGS` in `boottest.py`, matched exactly; the summary names each one seen,
and an allowed unit that no longer fails):

- `rpi-eeprom-update.service` fails: it reads the Raspberry Pi 5's bootloader EEPROM, which `virt`
  does not have.
- `arcade-agent.service` restarts and is activating (`auto-restart`): its converge fails at apt in
  the VM, by design, and `Restart=on-failure` tries it again ([the units](agent.md#the-units)).
- cloud-init warns `Could not find module named cc_netplan_nm_patch (searched [...])`, the whole
  message: Raspberry Pi's `cloud.cfg` lists the module, and Raspberry Pi's cloud-init package does
  not ship it; a cabinet skips it too.

What it proves: that the image's root file system boots to a running system; cloud-init applies a
NoCloud seed from the boot partition (user, password hash, SSH key, hostname) and, with the shipped
`network-config`, its fallback wired DHCP, rendered by NetworkManager; the SSH server makes host
keys and lets the user in; `arcade-growfs` grows the root; the agent's units start it after boot
and it reads the shipped `arcade.conf`, reads and validates the profile from the boot partition and
writes a well-formed, signed apt source for the release. What it does not prove: the Raspberry Pi
firmware, `config.txt`, the Pi kernel and its initramfs, device trees, the ControlBlock's SPI, Wi-Fi,
the console on HDMI, Wi-Fi or a `network-config` that sets something, an install from the
repository, or anything after the agent's apt step.

On a failure the job uploads `boot-test-<flavor>-<attempt>`: the serial console (`serial.log`),
QEMU's output, the report and summary, and `guest/`: cloud-init's logs, the agent's result and the
whole journal, read from the stopped disk with debugfs and journalctl, so they are there even when
nobody could log in.

### Running it

On any Linux host with `qemu-system-aarch64` (Debian and Ubuntu: `qemu-system-arm`), `xz`, mtools,
kmod's `depmod`, `openssl`, `ssh`, `debugfs` and `journalctl`:

```bash
python3 image/tests/boot/boottest.py run --image arcade-base-0.1.0.img.xz --tag v0.1.0 --out /tmp/boot
```

`--cache DIR` keeps the downloaded packages between runs; `--accel tcg` forces emulation.
`python3 -m unittest discover -s image/tests` tests its logic without QEMU.

## Changing it

- **A package in L0**: add it to `image/layer/arcade-os.yaml`'s `packages:`. If the image must
  always have it, add it to `REQUIRED_PACKAGES` in `image/imagecheck.py` (a test holds the two
  together). L0 stays minimal: anything a release can bring belongs in a package.
- **A boot partition default**: edit `image/boot-templates/` and the table above. The examples
  must stay between the markers and pass the smoke check's schema checks.
- **rpi-image-gen**: change `RPI_IMAGE_GEN_COMMIT` in `image/build.sh` to the full commit of a
  release tag, then check the layers this image names and overrides still exist with the same
  variables (`rpi-image-gen layer --describe <name>`), in particular `device-user-admin`'s sudo
  purge, `image-rpios`'s output name and `rpi-boot-firmware`'s `config.txt.d` fragments.
- **The size of the image**: `boot_part_size` and `root_part_size` in
  `image/config/arcade-base.yaml`; the root only has to hold L0, since `arcade-growfs` grows it.
- **The boot test's kernel**: take a newer snapshot's `linux-image-*-arm64-16k-unsigned` and
  `busybox-static` (path and `SHA256` from that snapshot's `dists/trixie/main/binary-arm64/Packages`)
  into `image/tests/boot/pins.json`, and run the boot test. A unit that newly fails in the VM is
  fixed, or allowed in `boottest.py` with the reason it cannot work there and does on a cabinet.
