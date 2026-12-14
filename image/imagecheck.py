#!/usr/bin/env python3
"""The base image's pure logic, standard library only: what the build and its smoke check decide.

Subcommands (each prints its result or fails naming why):

  version <release>                  the file-name and Debian versions of a release (tag, with or
                                     without its leading v); docs/profile.md#release-tags-and-package-versions
  keyring <artifact dir> <out>       the apt-pubkey artifact's one public key, written dearmored to <out>
  agent-deb <artifact dir>           the path of the debs-agent artifact's one arcade-agent .deb
  partitions <sfdisk json>           each partition's byte offset and size, one line each, for losetup
  uncomment <template>               the example a boot template carries between its BEGIN and END
                                     example markers, uncommented, for cloud-init's schema check
  check --boot D --root D --sfdisk-json F --keyring F --release R [--expect-fingerprint FPR]
                                     every property docs/image.md#what-the-smoke-check-proves lists,
                                     on the mounted partitions of a built image
  fingerprints <keyring>             the fingerprint of each primary key in a keyring (binary or armored)

The smoke check (image/inspect.sh) mounts the image and runs `check`; image/tests/ runs it on fake
trees, so each rule is proven here without an arm64 build.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import re
import sys
from dataclasses import dataclass
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
SCHEMA = REPO / "schema" / "profile.schema.json"

DEFAULT_PROFILE_LINE = "profile=file:///boot/firmware/profile.json"
FRONTEND_USER = "arcade"
FRONTEND_HOME = "/home/arcade"
HOSTNAME = "arcade"
KEYRING_PATH = "usr/share/keyrings/arcade-archive-keyring.gpg"
ARCADE_CLOUD_CFG = "etc/cloud/cloud.cfg.d/99_zz-arcade.cfg"
# The packages L0 is made of (docs/architecture.md#the-layers); the agent is checked by version too.
REQUIRED_PACKAGES = (
    "cloud-init",
    "rpi-cloud-init-mods",
    "cloud-guest-utils",
    "openssh-server",
    "nfs-common",
    "network-manager",
    "sudo",
    "python3",
    "linux-image-rpi-2712",
    "raspi-firmware",
)
# Password fields that mean "no password": locked or never set. An empty field means "no password
# needed", which is the opposite, and any other value is a hash someone baked in.
LOCKED_PASSWORDS = frozenset({"*", "!", "!!", "!*"})
BOOT_SEED_FILES = ("user-data", "meta-data", "network-config")
EXAMPLE_BEGIN = "# BEGIN example"
EXAMPLE_END = "# END example"


class CheckError(Exception):
    """A rule the image or an input breaks; the message names it."""


# Versions ------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Version:
    tag: str  # v0.1.0-pr.c0123456789ab
    plain: str  # 0.1.0-pr.c0123456789ab, used in file names
    debian: str  # 0.1.0~prc0123456789ab, the version of arcade's own packages


def release_pattern(schema_path: Path = SCHEMA) -> re.Pattern[str]:
    """The release tag rule, from its one home: the profile schema's `release` pattern."""
    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    return re.compile(schema["properties"]["release"]["pattern"])


def parse_version(release: str, pattern: re.Pattern[str] | None = None) -> Version:
    tag = release if release.startswith("v") else f"v{release}"
    if not (pattern or release_pattern()).fullmatch(tag):
        raise CheckError(f"release {release!r} is not a release tag (vX.Y.Z or a preview's vX.Y.Z-pr.<...>)")
    plain = tag[1:]
    # A preview's `-pr.` becomes `~pr` (docs/profile.md#release-tags-and-package-versions).
    return Version(tag=tag, plain=plain, debian=plain.replace("-pr.", "~pr", 1))


# Artifacts -----------------------------------------------------------------------------------------


def crc24(data: bytes) -> int:
    """OpenPGP's armor checksum (RFC 4880, section 6.1)."""
    crc = 0xB704CE
    for byte in data:
        crc ^= byte << 16
        for _ in range(8):
            crc <<= 1
            if crc & 0x1000000:
                crc ^= 0x1864CFB
    return crc & 0xFFFFFF


def dearmor(text: str) -> bytes:
    """The binary packets of one ASCII-armored public key block, its checksum verified when present."""
    lines = [line.strip() for line in text.splitlines()]
    try:
        start = lines.index("-----BEGIN PGP PUBLIC KEY BLOCK-----")
        end = lines.index("-----END PGP PUBLIC KEY BLOCK-----", start)
    except ValueError as error:
        raise CheckError("not an ASCII-armored public key block") from error
    body = lines[start + 1 : end]
    # Armor headers (Version:, Comment:) end at the first blank line; without headers there may be none.
    if "" in body:
        body = body[body.index("") + 1 :]
    checksum = None
    if body and body[-1].startswith("="):
        checksum = body.pop()[1:]
    data = base64.b64decode("".join(body), validate=True)
    if checksum is not None and int.from_bytes(base64.b64decode(checksum), "big") != crc24(data):
        raise CheckError("armor checksum does not match")
    if not is_binary_openpgp(data):
        raise CheckError("armored block does not hold OpenPGP packets")
    return data


def is_binary_openpgp(data: bytes) -> bool:
    # Every OpenPGP packet header has bit 7 set; a public key starts with tag 6 (old 0x99, new 0xC6).
    return len(data) > 2 and data[0] in (0x98, 0x99, 0x9A, 0xC6)


def packets(data: bytes) -> list[tuple[int, bytes]]:
    """(tag, body) of each OpenPGP packet in a binary keyring (RFC 4880, section 4.2)."""
    out, i = [], 0
    while i < len(data):
        header = data[i]
        if not header & 0x80:
            raise CheckError(f"byte {i} of the keyring is not an OpenPGP packet header")
        if header & 0x40:  # new format
            tag, i = header & 0x3F, i + 1
            first = data[i]
            if first < 192:
                length, i = first, i + 1
            elif first < 224:
                length, i = ((first - 192) << 8) + data[i + 1] + 192, i + 2
            elif first == 255:
                length, i = int.from_bytes(data[i + 1 : i + 5], "big"), i + 5
            else:
                raise CheckError("partial-length packets do not occur in a keyring")
        else:  # old format
            tag, kind, i = (header >> 2) & 0x0F, header & 0x03, i + 1
            if kind == 3:
                raise CheckError("indeterminate-length packets do not occur in a keyring")
            size = (1, 2, 4)[kind]
            length, i = int.from_bytes(data[i : i + size], "big"), i + size
        if i + length > len(data):
            raise CheckError("the keyring ends inside a packet")
        out.append((tag, data[i : i + length]))
        i += length
    return out


def fingerprints(keyring: bytes) -> list[str]:
    """The v4 fingerprint of each primary key in a binary keyring, as gpg prints it."""
    found = []
    for tag, body in packets(keyring):
        if tag == 6:
            if not body or body[0] != 4:
                raise CheckError(f"a primary key of version {body[0] if body else '?'}, expected 4")
            found.append(hashlib.sha1(b"\x99" + len(body).to_bytes(2, "big") + body).hexdigest().upper())
    return found


def pick_keyring(artifact: Path) -> bytes:
    """The one public key in the apt-pubkey artifact, binary: a dearmored *.gpg, else the *.asc dearmored."""
    files = sorted(p for p in artifact.rglob("*") if p.is_file())
    binary = [p for p in files if p.suffix == ".gpg" and is_binary_openpgp(p.read_bytes())]
    if len(binary) == 1:
        return binary[0].read_bytes()
    if len(binary) > 1:
        raise CheckError(f"apt-pubkey holds {len(binary)} binary keys, expected one: {[p.name for p in binary]}")
    armored = [p for p in files if p.suffix in (".asc", ".gpg") and b"BEGIN PGP PUBLIC KEY BLOCK" in p.read_bytes()]
    if len(armored) == 1:
        return dearmor(armored[0].read_text(encoding="ascii"))
    raise CheckError(f"apt-pubkey holds no single public key (files: {[p.name for p in files]})")


def pick_agent_deb(artifact: Path) -> Path:
    debs = sorted(artifact.rglob("arcade-agent_*.deb"))
    if len(debs) != 1:
        raise CheckError(f"debs-agent holds {len(debs)} arcade-agent .deb files, expected one")
    return debs[0]


# Boot templates ------------------------------------------------------------------------------------


def uncomment_example(text: str) -> str:
    """The lines between the example markers with their leading "# " (or "#") removed."""
    lines = text.splitlines()
    try:
        start = lines.index(EXAMPLE_BEGIN)
        end = lines.index(EXAMPLE_END, start)
    except ValueError as error:
        raise CheckError(f"no {EXAMPLE_BEGIN!r} ... {EXAMPLE_END!r} block") from error
    out = []
    for line in lines[start + 1 : end]:
        if line.startswith("# "):
            out.append(line[2:])
        elif line.startswith("#"):
            out.append(line[1:])
        else:
            raise CheckError(f"example line is not commented: {line!r}")
    header = "#cloud-config\n" if lines and lines[0] == "#cloud-config" else ""
    return header + "\n".join(out) + "\n"


def active_lines(text: str) -> list[str]:
    """The lines of a YAML or config file that are neither blank nor comments."""
    return [line for line in text.splitlines() if line.strip() and not line.lstrip().startswith("#")]


def config_txt_includes(text: str, name: str) -> bool:
    """Whether config.txt includes `name` for every board: with no filter, or under [all]."""
    section = "all"
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip()
        if line.startswith("[") and line.endswith("]"):
            section = line[1:-1].strip().lower()
        elif line == f"include {name}" and section == "all":
            return True
    return False


# The built image -----------------------------------------------------------------------------------


def dpkg_installed(status_text: str) -> dict[str, str]:
    """Package name to version, for every package dpkg's status file says is installed."""
    installed = {}
    for stanza in status_text.split("\n\n"):
        fields = {}
        for line in stanza.splitlines():
            if line and not line[0].isspace() and ": " in line:
                key, value = line.split(": ", 1)
                fields[key] = value
        if fields.get("Status") == "install ok installed" and "Package" in fields:
            installed[fields["Package"]] = fields.get("Version", "")
    return installed


def partition_extents(sfdisk: dict) -> list[tuple[int, int]]:
    """Byte offset and size of each partition, so the smoke check needs no partition scan (and no udev)."""
    table = sfdisk["partitiontable"]
    sector = int(table.get("sectorsize", 512))
    return [(int(p["start"]) * sector, int(p["size"]) * sector) for p in table["partitions"]]


def check_partitions(sfdisk: dict) -> list[str]:
    problems = []
    table = sfdisk.get("partitiontable", {})
    parts = table.get("partitions", [])
    if table.get("label") != "dos":
        problems.append(f"partition table is {table.get('label')!r}, expected an MBR (dos) table")
    if len(parts) != 2:
        return problems + [f"{len(parts)} partitions, expected boot and root"]
    boot, root = parts
    if boot.get("type", "").lower() != "c":
        problems.append(f"partition 1 has type {boot.get('type')!r}, expected c (FAT32 LBA)")
    if not boot.get("bootable"):
        problems.append("partition 1 is not marked bootable")
    if root.get("type", "").lower() != "83":
        problems.append(f"partition 2 has type {root.get('type')!r}, expected 83 (Linux)")
    return problems


def cloud_distro(text: str) -> str | None:
    """`system_info.distro` as a cloud-init config file sets it (top-level mapping, block style), or None."""
    in_system_info = False
    for line in text.splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if not line[0].isspace():
            in_system_info = re.match(r"system_info:\s*$", line) is not None
            inline = re.match(r"system_info:\s*\{.*\bdistro:\s*([\w.-]+)", line)
            if inline:
                return inline.group(1)
        elif in_system_info:
            match = re.match(r"\s+distro:\s*['\"]?([\w.-]+)['\"]?\s*(#.*)?$", line)
            if match:
                return match.group(1)
    return None


def disk_id(sfdisk: dict) -> str:
    """The MBR disk identifier as PARTUUIDs spell it (eight lowercase hex digits), or ''."""
    raw = str(sfdisk.get("partitiontable", {}).get("id", ""))
    return f"{int(raw, 16):08x}" if re.fullmatch(r"0x[0-9a-fA-F]{1,8}", raw) else ""


def check_cmdline(text: str, sfdisk: dict) -> list[str]:
    """The kernel command line finds the root partition of this very image and boots its init."""
    problems = []
    words = text.split()
    roots = [w[len("root="):] for w in words if w.startswith("root=")]
    expected = f"PARTUUID={disk_id(sfdisk)}-02"
    if roots != [expected]:
        problems.append(f"cmdline.txt has root={roots}, expected exactly {expected} (the image's disk id)")
    if "rootwait" not in words:
        problems.append("cmdline.txt has no rootwait")
    if any(w.startswith("init=") for w in words):
        problems.append("cmdline.txt sets init=")
    return problems


def check_boot(boot: Path, version: Version, sfdisk: dict | None = None) -> list[str]:
    problems = []

    def read(name: str) -> str | None:
        path = boot / name
        if not path.is_file():
            problems.append(f"boot partition has no {name}")
            return None
        return path.read_text(encoding="utf-8", errors="replace")

    for name in ("kernel_2712.img", "bcm2712-rpi-5-b.dtb", "cmdline.txt"):
        if not (boot / name).is_file():
            problems.append(f"boot partition has no {name}")
    cmdline = boot / "cmdline.txt"
    if cmdline.is_file() and sfdisk is not None:
        problems += check_cmdline(cmdline.read_text(encoding="utf-8", errors="replace"), sfdisk)
    config = read("config.txt")
    if config is not None and not config_txt_includes(config, "arcade.txt"):
        problems.append("config.txt does not include arcade.txt for every board")
    arcade_txt = boot / "arcade.txt"
    if not arcade_txt.is_file():
        problems.append("boot partition has no arcade.txt")
    elif arcade_txt.stat().st_size:
        problems.append("arcade.txt is not empty (a package owns its content)")
    conf = read("arcade.conf")
    if conf is not None and active_lines(conf) != [DEFAULT_PROFILE_LINE]:
        problems.append(f"arcade.conf does not hold exactly {DEFAULT_PROFILE_LINE!r}")
    for name in BOOT_SEED_FILES:
        text = read(name)
        if text is not None and active_lines(text) and name != "meta-data":
            problems.append(f"{name} sets something: the image ships it as comments only")
    user_data = (boot / "user-data").read_text(encoding="utf-8") if (boot / "user-data").is_file() else ""
    if user_data and not user_data.startswith("#cloud-config\n"):
        problems.append("user-data does not start with #cloud-config")
    if (boot / "profile.json").exists():
        problems.append("boot partition carries a profile.json: a cabinet's owner writes it")
    # The starter profile must name this image's own release, so that it works copied as it is
    # (docs/image.md#the-boot-partition).
    example = read("profile.json.example")
    if example is not None:
        try:
            named = json.loads(example).get("release")
        except (json.JSONDecodeError, AttributeError):
            named = None
            problems.append("profile.json.example is not a JSON object")
        if named is not None and named != version.tag:
            problems.append(f"profile.json.example names release {named!r}, expected this image's {version.tag!r}")
    return problems


def check_trust(root: Path, keyring: bytes, fingerprint: str) -> list[str]:
    """The image trusts exactly the expected key (docs/image.md#what-the-smoke-check-proves): its
    keyring holds that one primary key, and no keyring apt reads holds any other arcade key."""
    problems = []
    expected = fingerprint.upper()
    try:
        held = fingerprints(keyring)
    except CheckError as error:
        return [f"the keyring is not an OpenPGP keyring: {error}"]
    if held != [expected]:
        problems.append(f"the keyring holds {held or 'no key'}, expected exactly {expected}")
    for folder in ("etc/apt/trusted.gpg.d", "etc/apt/keyrings", "usr/share/keyrings"):
        for path in sorted((root / folder).rglob("*")) if (root / folder).is_dir() else []:
            if path.is_file() and path.relative_to(root).as_posix() != KEYRING_PATH and "arcade" in path.name:
                problems.append(f"/{path.relative_to(root)} is another arcade keyring")
    return problems


def check_root(root: Path, keyring: bytes, version: Version) -> list[str]:
    problems = []

    def text(rel: str) -> str:
        path = root / rel
        return path.read_text(encoding="utf-8", errors="replace") if path.is_file() else ""

    installed = dpkg_installed(text("var/lib/dpkg/status"))
    for package in REQUIRED_PACKAGES:
        if package not in installed:
            problems.append(f"{package} is not installed")
    # The Raspberry Pi kernel's modules, with the index udev and modprobe read.
    kernels = sorted(name[len("linux-image-"):] for name in installed
                     if re.fullmatch(r"linux-image-[0-9][^ ]*-rpi-2712", name))
    if not kernels:
        problems.append("no linux-image-<version>-rpi-2712 kernel package is installed")
    for kver in kernels:
        dep = root / "usr/lib/modules" / kver / "modules.dep"
        if not dep.is_file() or not dep.stat().st_size:
            problems.append(f"/usr/lib/modules/{kver}/modules.dep is missing or empty")
    agent = installed.get("arcade-agent")
    if agent is None:
        problems.append("arcade-agent is not installed")
    elif agent != version.debian:
        problems.append(f"arcade-agent is {agent}, expected {version.debian} (release {version.tag})")

    # cloud-init reads the NoCloud seed from the boot partition, as Raspberry Pi OS configures it.
    cloud_cfg = "\n".join(
        text(str(p.relative_to(root))) for p in sorted((root / "etc/cloud/cloud.cfg.d").glob("*.cfg"))
    )
    compact = re.sub(r"\s+", "", cloud_cfg)
    if "datasource_list:[NoCloud,None]" not in compact:
        problems.append("cloud-init's datasource_list is not [ NoCloud, None ]")
    if "seedfrom:file:///boot/firmware" not in compact:
        problems.append("cloud-init's NoCloud seed is not file:///boot/firmware")
    # Debian's distro class: Raspberry Pi's would rename the frontend user to user-data's admin
    # (docs/image.md#first-boot). cloud-init merges cloud.cfg.d in name order, a later file winning,
    # so arcade's file must be the last one that sets the distro.
    if cloud_distro(text(ARCADE_CLOUD_CFG)) != "debian":
        problems.append(f"/{ARCADE_CLOUD_CFG} does not set cloud-init's distro to debian")
    setters = [p.name for p in sorted((root / "etc/cloud/cloud.cfg.d").glob("*.cfg"))
               if cloud_distro(text(str(p.relative_to(root)))) is not None]
    if setters and setters[-1] != Path(ARCADE_CLOUD_CFG).name:
        problems.append(f"cloud.cfg.d/{setters[-1]} sets cloud-init's distro after {Path(ARCADE_CLOUD_CFG).name}")
    if (root / "etc/cloud/cloud-init.disabled").exists():
        problems.append("cloud-init is disabled (/etc/cloud/cloud-init.disabled)")
    wants = list((root / "etc/systemd/system").glob("*.wants/*"))
    enabled = {p.name for p in wants}
    if not any(name.startswith("cloud-init") or name.startswith("cloud-config") for name in enabled):
        problems.append("no cloud-init unit is enabled")
    # The agent's timers: dh_installsystemd enables them when arcade-agent is installed in the chroot,
    # and without the boot timer a fresh card never converges (docs/agent.md#the-timer).
    for unit in ("NetworkManager.service", "arcade-growfs.service", "arcade-agent.timer", "arcade-agent-boot.timer"):
        if unit not in enabled:
            problems.append(f"{unit} is not enabled")
    if not enabled & {"ssh.service", "sshd.service"}:
        problems.append("the SSH server is not enabled")
    if list((root / "etc/ssh").glob("ssh_host_*")):
        problems.append("SSH host keys are baked into the image (each cabinet makes its own at boot)")

    # No password anywhere, and no login but the ones cloud-init makes.
    for line in text("etc/shadow").splitlines():
        fields = line.split(":")
        if len(fields) > 1 and fields[1] not in LOCKED_PASSWORDS:
            problems.append(f"account {fields[0]} has a password set")
    frontend = None
    for line in text("etc/passwd").splitlines():
        fields = line.split(":")
        if len(fields) < 7:
            continue
        name, uid, home = fields[0], int(fields[2]), fields[5]
        if name == FRONTEND_USER:
            frontend = home
        elif 1000 <= uid < 60000:
            problems.append(f"the image carries a login account {name} (uid {uid}); cloud-init creates the admin")
    if frontend is None:
        problems.append(f"there is no {FRONTEND_USER} user")
    elif frontend != FRONTEND_HOME:
        problems.append(f"{FRONTEND_USER}'s home is {frontend}, expected {FRONTEND_HOME}")
    for line in text("etc/group").splitlines():
        fields = line.split(":")
        if len(fields) == 4 and fields[0] in ("sudo", "admin", "wheel") and FRONTEND_USER in fields[3].split(","):
            problems.append(f"{FRONTEND_USER} is in the {fields[0]} group")
    sudoers = root / "etc/sudoers.d"
    for path in sorted(sudoers.iterdir()) if sudoers.is_dir() else []:
        if path.is_file() and re.search(rf"^\s*{FRONTEND_USER}\s", path.read_text(errors="replace"), re.M):
            problems.append(f"{path.name} grants {FRONTEND_USER} sudo")
    for keys in (root / "root/.ssh/authorized_keys", root / FRONTEND_HOME.lstrip("/") / ".ssh/authorized_keys"):
        if keys.is_file() and active_lines(keys.read_text(errors="replace")):
            problems.append(f"{keys.relative_to(root)} holds keys")

    if (root / KEYRING_PATH).is_file():
        if (root / KEYRING_PATH).read_bytes() != keyring:
            problems.append(f"/{KEYRING_PATH} is not this run's apt-pubkey")
    else:
        problems.append(f"/{KEYRING_PATH} is missing")
    for path in sorted((root / "etc/apt").rglob("*")):
        if path.is_file() and "mcurcio/arcade" in path.read_text(errors="replace"):
            problems.append(f"{path.relative_to(root)} names arcade's repository (the agent writes that source)")
    if text("etc/hostname").strip() != HOSTNAME:
        problems.append(f"hostname is {text('etc/hostname').strip()!r}, expected {HOSTNAME!r}")
    return problems


def check_image(
    boot: Path, root: Path, sfdisk: dict, keyring: bytes, version: Version, fingerprint: str | None = None
) -> list[str]:
    problems = check_partitions(sfdisk) + check_boot(boot, version, sfdisk) + check_root(root, keyring, version)
    return problems + (check_trust(root, keyring, fingerprint) if fingerprint else [])


# Command line --------------------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("version")
    p.add_argument("release")
    p.add_argument("--field", choices=("tag", "plain", "debian"))
    p = sub.add_parser("keyring")
    p.add_argument("artifact", type=Path)
    p.add_argument("out", type=Path)
    p = sub.add_parser("agent-deb")
    p.add_argument("artifact", type=Path)
    p = sub.add_parser("partitions")
    p.add_argument("sfdisk_json", type=Path)
    p = sub.add_parser("uncomment")
    p.add_argument("template", type=Path)
    p = sub.add_parser("check")
    p.add_argument("--boot", type=Path, required=True)
    p.add_argument("--root", type=Path, required=True)
    p.add_argument("--sfdisk-json", type=Path, required=True)
    p.add_argument("--keyring", type=Path, required=True)
    p.add_argument("--release", required=True)
    p.add_argument("--expect-fingerprint", help="the one key the image must trust (a release: the stable key)")
    p = sub.add_parser("fingerprints")
    p.add_argument("keyring", type=Path)
    args = parser.parse_args(argv)

    try:
        if args.command == "version":
            version = parse_version(args.release)
            if args.field:
                print(getattr(version, args.field))
            else:
                print(f"tag={version.tag}\nplain={version.plain}\ndebian={version.debian}")
        elif args.command == "keyring":
            args.out.write_bytes(pick_keyring(args.artifact))
        elif args.command == "agent-deb":
            print(pick_agent_deb(args.artifact))
        elif args.command == "partitions":
            for offset, size in partition_extents(json.loads(args.sfdisk_json.read_text())):
                print(offset, size)
        elif args.command == "fingerprints":
            data = args.keyring.read_bytes()
            for fpr in fingerprints(data if is_binary_openpgp(data) else dearmor(data.decode("ascii"))):
                print(fpr)
        elif args.command == "uncomment":
            sys.stdout.write(uncomment_example(args.template.read_text(encoding="utf-8")))
        else:
            problems = check_image(
                args.boot,
                args.root,
                json.loads(args.sfdisk_json.read_text()),
                args.keyring.read_bytes(),
                parse_version(args.release),
                args.expect_fingerprint,
            )
            for problem in problems:
                print(f"FAIL: {problem}")
            if problems:
                return 1
            print("OK: the image is what docs/image.md#what-the-smoke-check-proves says")
    except CheckError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
