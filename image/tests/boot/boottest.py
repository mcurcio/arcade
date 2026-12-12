#!/usr/bin/env python3
"""The base image's boot test (docs/image.md#the-boot-test): boots a built image in QEMU and checks
its first boot from the outside, the way a cabinet's owner would after flashing it.

    boottest.py run --image IMG[.xz] --tag TAG --out DIR [--cache DIR] [--accel auto|kvm|tcg]
                    [--deadline SECONDS]
    boottest.py serve --root DIR --log FILE      one HTTP exchange on stdin/stdout (QEMU's guestfwd)

`run` copies the image, writes a NoCloud seed onto its boot partition as docs/runbook-first-flash.md
says (a generated user, password hash and SSH key, a fixed address, a profile URL), boots it on
QEMU's `virt` machine under the pinned Debian kernel (pins.json), and then checks over SSH, with
event-gated waits under one deadline: the login, cloud-init, systemd, the root partition's growth,
and arcade-agent's first converge against a profile served from this host. It writes the serial
console, a report and, when it can still log in, the guest's journal to --out, and exits 1 naming
every check that failed.

Standard library only; needs qemu-system-aarch64, xz, mtools (mcopy), depmod (kmod), openssl and
ssh on the host. Nothing it generates (keys, password) outlives the run.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import lzma
import os
import platform
import re
import secrets
import shlex
import shutil
import signal
import socket
import stat
import struct
import subprocess
import sys
import tarfile
import time
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import BinaryIO, Callable

HERE = Path(__file__).resolve().parent
PINS = HERE / "pins.json"
INIT = HERE / "init"
SNAPSHOT_URL = "https://snapshot.debian.org/archive/debian/{snapshot}/{path}"

# The guest's network: QEMU's user-mode network (10.0.2.0/24, gateway 10.0.2.2, DNS 10.0.2.3) with
# restrict=on, so the guest reaches nothing but the two forwards below. The seed gives the guest a
# fixed address that DHCP never hands out, so reaching it proves network-config was applied, and no
# name server: nothing could answer, and without one apt fails at once instead of after timeouts.
GUEST_MAC = "52:54:00:a7:c0:01"
GUEST_IP = "10.0.2.20"
GATEWAY = "10.0.2.2"
PROFILE_IP = "10.0.2.100"  # guestfwd: the guest's HTTP to here is answered by `serve` on this host
PROFILE_URL = f"http://{PROFILE_IP}/profile.json"
USER = "tester"
HOSTNAME = "arcade-boot-test"
# Bigger than the image, as every SD card is: arcade-growfs must grow the root into the rest.
DISK_BYTES = 4 * 1024**3
ROOT_DEVICE = "/dev/vda2"
CMDLINE = f"console=ttyAMA0,115200 root={ROOT_DEVICE} ro fsck.repair=yes rootwait"
# The modules the initramfs loads to mount the root, dependencies from modules.dep first. ext4 asks the
# crypto API for crc32c, which no initramfs modprobe would answer, so its driver is loaded first.
INITRAMFS_MODULES = ("virtio_blk", "crc32c_generic", "ext4")
APT_SOURCE = "/etc/apt/sources.list.d/arcade.sources"
AGENT_RESULT = "/var/lib/arcade-agent/last-result.json"
LOGIN_GRACE = 300
AGENT_UNITS_ENABLED = ("arcade-agent-boot.timer", "arcade-agent.timer", "arcade-dpkg-repair.service",
                       "arcade-setup-message.service")

# Units allowed to have failed after first boot, each with the reason it fails in the VM and not on a
# cabinet. Anything else that failed fails the test. Keep it short: every entry is a gap.
ALLOWED_FAILED_UNITS = {
    "rpi-eeprom-update.service": "it reads the Raspberry Pi 5's bootloader EEPROM, which the virt machine does not have",
}
# cloud-init warnings allowed in `cloud-init status`'s recoverable errors, each with its reason.
ALLOWED_CLOUD_INIT_WARNINGS = {
    "Could not find module named cc_netplan_nm_patch": "Raspberry Pi's cloud.cfg lists netplan_nm_patch among the "
    "final modules, and Raspberry Pi's cloud-init package does not ship it; on a cabinet too, the module is skipped",
}
FRONTEND_USER = "arcade:x:1000:1000::/home/arcade:/bin/bash"


class BootTestError(Exception):
    pass


# Pins and packages ---------------------------------------------------------------------------------


def load_pins(path: Path = PINS) -> dict:
    pins = json.loads(path.read_text())
    if not re.fullmatch(r"[0-9]{8}T[0-9]{6}Z", pins.get("snapshot", "")):
        raise BootTestError(f"{path}: snapshot must be a snapshot.debian.org timestamp")
    for name in ("kernel", "busybox"):
        package = pins["packages"][name]
        if not re.fullmatch(r"pool/main/[^ ]+_arm64\.deb", package["path"]):
            raise BootTestError(f"{path}: {name} is not an arm64 pool path")
        if not re.fullmatch(r"[0-9a-f]{64}", package["sha256"]):
            raise BootTestError(f"{path}: {name} has no SHA-256")
    return pins


def fetch_package(pins: dict, name: str, cache: Path, opener: Callable = urllib.request.urlopen) -> Path:
    """The pinned package, from the cache or snapshot.debian.org, checked by SHA-256 either way."""
    package = pins["packages"][name]
    target = cache / f"{package['sha256']}.deb"
    if target.exists() and hashlib.sha256(target.read_bytes()).hexdigest() == package["sha256"]:
        return target
    url = SNAPSHOT_URL.format(snapshot=pins["snapshot"], path=package["path"])
    cache.mkdir(parents=True, exist_ok=True)
    last: Exception | None = None
    for attempt in range(5):  # snapshot.debian.org is slow and drops connections at times
        try:
            with opener(url, timeout=120) as response:
                data = response.read()
            if hashlib.sha256(data).hexdigest() != package["sha256"]:
                raise BootTestError(f"{url}: SHA-256 is not the pinned one")
            partial = target.with_suffix(".partial")
            partial.write_bytes(data)
            partial.replace(target)
            return target
        except BootTestError:
            raise
        except OSError as error:
            last = error
            time.sleep(5 * (attempt + 1))
    raise BootTestError(f"{url}: {last}")


def deb_data(deb: Path) -> tarfile.TarFile:
    """The data.tar.* member of a .deb (an ar archive), opened for reading."""
    data = deb.read_bytes()
    if not data.startswith(b"!<arch>\n"):
        raise BootTestError(f"{deb} is not a .deb")
    offset = 8
    while offset + 60 <= len(data):
        header = data[offset:offset + 60]
        name = header[:16].decode().strip().rstrip("/")
        size = int(header[48:58].decode().strip())
        body = data[offset + 60:offset + 60 + size]
        if name.startswith("data.tar"):
            return tarfile.open(fileobj=io.BytesIO(body), mode="r:*")
        offset += 60 + size + (size % 2)
    raise BootTestError(f"{deb} has no data.tar member")


def extract(deb: Path, dest: Path) -> None:
    with deb_data(deb) as tar:
        tar.extractall(dest, filter="data")


# The initramfs -------------------------------------------------------------------------------------


def module_order(modules_dep: str, names: tuple[str, ...]) -> list[str]:
    """Module paths (relative to the kernel's module directory) in load order: each one's
    dependencies before it, every path once. modules.dep lists a module's dependencies with the one it
    needs loaded first last."""
    deps: dict[str, list[str]] = {}
    for line in modules_dep.splitlines():
        if ":" in line:
            module, rest = line.split(":", 1)
            deps[module.strip()] = rest.split()
    by_name = {re.sub(r"\.ko(\.[a-z]+)?$", "", Path(m).name).replace("-", "_"): m for m in deps}
    order: list[str] = []
    for name in names:
        if name not in by_name:
            raise BootTestError(f"modules.dep has no {name}")
        for module in [*reversed(deps[by_name[name]]), by_name[name]]:
            if module not in order:
                order.append(module)
    return order


def decompress_module(data: bytes, name: str) -> bytes:
    if name.endswith(".xz"):
        return lzma.decompress(data)
    if name.endswith(".ko"):
        return data
    raise BootTestError(f"{name}: unknown module compression")


def cpio_newc(entries: list[tuple[str, int, bytes]], out: BinaryIO) -> None:
    """An uncompressed newc cpio archive (the kernel's initramfs format) of (path, mode, data)
    entries; a symlink's data is its target. Times, owners and inode numbers are fixed, so the same
    entries give the same bytes."""

    def record(name: str, mode: int, data: bytes, ino: int) -> None:
        encoded = name.encode() + b"\0"
        fields = [ino, mode, 0, 0, 1, 0, len(data), 0, 0, 0, 0, len(encoded), 0]
        header = b"070701" + b"".join(f"{f:08x}".encode() for f in fields)
        out.write(header + encoded)
        out.write(b"\0" * (-(len(header) + len(encoded)) % 4))
        out.write(data)
        out.write(b"\0" * (-len(data) % 4))

    for ino, (name, mode, data) in enumerate(sorted(entries), start=1):
        record(name, mode, data, ino)
    record("TRAILER!!!", 0, b"", 0)


def tree_entries(base: Path, prefix: str) -> list[tuple[str, int, bytes]]:
    entries = [(prefix, stat.S_IFDIR | 0o755, b"")]
    for path in sorted(base.rglob("*")):
        name = f"{prefix}/{path.relative_to(base).as_posix()}"
        if path.is_symlink():
            entries.append((name, stat.S_IFLNK | 0o777, os.readlink(path).encode()))
        elif path.is_dir():
            entries.append((name, stat.S_IFDIR | 0o755, b""))
        else:
            entries.append((name, stat.S_IFREG | 0o644, path.read_bytes()))
    return entries


@dataclass
class Guest:
    kernel: Path
    initrd: Path
    kver: str


def build_guest(pins: dict, cache: Path, work: Path) -> Guest:
    """The pinned kernel, and an initramfs of busybox, init, the kernel's whole module tree (with a
    modules.dep from the host's depmod) and the root disk's driver decompressed for insmod."""
    kernel_dir, busybox_dir = work / "kernel-deb", work / "busybox-deb"
    extract(fetch_package(pins, "kernel", cache), kernel_dir)
    extract(fetch_package(pins, "busybox", cache), busybox_dir)
    module_root = kernel_dir / "usr" / "lib" / "modules"
    kvers = [p.name for p in module_root.iterdir()] if module_root.is_dir() else []
    if len(kvers) != 1:
        raise BootTestError(f"the kernel package holds {len(kvers)} module trees, not one")
    kver = kvers[0]
    kernel = kernel_dir / "boot" / f"vmlinuz-{kver}"

    stage = work / "initramfs-modules"
    shutil.rmtree(stage, ignore_errors=True)
    (stage / "lib" / "modules").mkdir(parents=True)
    shutil.copytree(module_root / kver, stage / "lib" / "modules" / kver, symlinks=True)
    subprocess.run(["depmod", "-b", str(stage), kver], check=True)
    moddir = stage / "lib" / "modules" / kver
    order = module_order((moddir / "modules.dep").read_text(), INITRAMFS_MODULES)

    entries: list[tuple[str, int, bytes]] = [
        ("bin", stat.S_IFDIR | 0o755, b""),
        ("bin/busybox", stat.S_IFREG | 0o755, (busybox_dir / "usr" / "bin" / "busybox").read_bytes()),
        ("bin/sh", stat.S_IFLNK | 0o777, b"busybox"),
        ("init", stat.S_IFREG | 0o755, INIT.read_bytes()),
        ("kver", stat.S_IFREG | 0o644, kver.encode() + b"\n"),
        ("lib", stat.S_IFDIR | 0o755, b""),
        ("initmods", stat.S_IFDIR | 0o755, b""),
    ]
    names = []
    for i, module in enumerate(order):
        bare = re.sub(r"\.xz$", "", Path(module).name)
        name = f"{i:02d}-{bare}"
        entries.append((f"initmods/{name}", stat.S_IFREG | 0o644, decompress_module((moddir / module).read_bytes(), module)))
        names.append(name)
    entries.append(("initmods/order", stat.S_IFREG | 0o644, "".join(f"{n}\n" for n in names).encode()))
    entries += tree_entries(stage / "lib" / "modules", "lib/modules")
    initrd = work / "initrd.cpio"
    with initrd.open("wb") as out:
        cpio_newc(entries, out)
    return Guest(kernel=kernel, initrd=initrd, kver=kver)


# The disk and its seed -----------------------------------------------------------------------------


def mbr_partitions(head: bytes) -> list[tuple[int, int]]:
    """(byte offset, byte size) of each primary partition in an MBR."""
    if len(head) < 512 or head[510:512] != b"\x55\xaa":
        raise BootTestError("the image has no MBR")
    parts = []
    for i in range(4):
        entry = head[446 + 16 * i:446 + 16 * (i + 1)]
        start, sectors = struct.unpack("<II", entry[8:16])
        if entry[4] and sectors:
            parts.append((start * 512, sectors * 512))
    return parts


@dataclass
class Seed:
    """What the owner writes onto the boot partition before the first boot (docs/runbook-first-flash.md)."""

    public_key: str
    password_hash: str
    tag: str
    files: dict[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.files = {
            "user-data": user_data(self.public_key, self.password_hash),
            "network-config": NETWORK_CONFIG,
            "arcade.conf": f"profile={PROFILE_URL}\n",
        }


def user_data(public_key: str, password_hash: str) -> str:
    """docs/runbook-first-flash.md's user-data, filled in."""
    return (
        "#cloud-config\n"
        f"hostname: {HOSTNAME}\n"
        "timezone: Etc/UTC\n"
        "users:\n"
        f"  - name: {USER}\n"
        "    groups: [adm, sudo, video, input, render, plugdev, netdev]\n"
        "    shell: /bin/bash\n"
        '    sudo: "ALL=(ALL) NOPASSWD:ALL"\n'
        "    lock_passwd: false\n"
        f'    passwd: "{password_hash}"\n'
        "    ssh_authorized_keys:\n"
        f'      - "{public_key}"\n'
        "ssh_pwauth: false\n"
    )


NETWORK_CONFIG = (
    "network:\n"
    "  version: 2\n"
    "  ethernets:\n"
    "    lan:\n"
    "      match:\n"
    f'        macaddress: "{GUEST_MAC}"\n'
    f"      addresses: [{GUEST_IP}/24]\n"
    "      routes:\n"
    f"        - to: default\n"
    f"          via: {GATEWAY}\n"
)


def test_profile(tag: str) -> dict:
    """A minimal valid profile naming the image's own release, with generic values."""
    return {"release": tag, "systems": ["nes"], "mounts": {"roms": {"source": "nas.example:/srv/roms"}}}


def prepare_disk(image: Path, disk: Path, seed: Seed, work: Path) -> tuple[int, int]:
    """The image copied to `disk` (decompressed, grown to DISK_BYTES) with the seed written onto its
    boot partition; returns the root partition's byte offset and its size as flashed."""
    if image.suffix == ".xz":
        with disk.open("wb") as out:
            subprocess.run(["xz", "-T0", "-dc", str(image)], stdout=out, check=True)
    else:
        shutil.copyfile(image, disk)
    with disk.open("rb") as f:
        parts = mbr_partitions(f.read(512))
    if len(parts) != 2:
        raise BootTestError(f"the image has {len(parts)} partitions, not two")
    if disk.stat().st_size > DISK_BYTES:
        raise BootTestError("the image is bigger than the boot test's disk")
    os.truncate(disk, DISK_BYTES)
    seed_dir = work / "seed"
    seed_dir.mkdir(exist_ok=True)
    for name, text in seed.files.items():
        (seed_dir / name).write_text(text)
        subprocess.run(["mcopy", "-o", "-i", f"{disk}@@{parts[0][0]}", str(seed_dir / name), f"::/{name}"],
                       check=True, env={**os.environ, "MTOOLS_SKIP_CHECK": "1"})
    return parts[1]


def make_key(work: Path) -> tuple[Path, str]:
    key = work / "id_ed25519"
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", f"{USER}@boot-test", "-f", str(key)],
                   check=True)
    return key, (work / "id_ed25519.pub").read_text().strip()


def make_password_hash() -> str:
    """docs/runbook-first-flash.md's `openssl passwd -6`, of a password nobody keeps."""
    password = secrets.token_urlsafe(18)
    return subprocess.run(["openssl", "passwd", "-6", "-stdin"], input=password, capture_output=True, text=True,
                          check=True).stdout.strip()


# QEMU ----------------------------------------------------------------------------------------------


def pick_accel(choice: str) -> str:
    """kvm only where it can run this guest (an arm64 host with a usable /dev/kvm), else tcg."""
    usable = platform.machine() in ("aarch64", "arm64") and os.access("/dev/kvm", os.R_OK | os.W_OK)
    if choice == "kvm" and not usable:
        raise BootTestError("--accel kvm, but this host has no usable /dev/kvm for an arm64 guest")
    if choice == "auto":
        return "kvm" if usable else "tcg"
    return choice


def qemu_argv(accel: str, guest: Guest, disk: Path, serial: Path, ssh_port: int, serve_cmd: str,
              cpus: int, memory_mb: int = 2048) -> list[str]:
    # QEMU's option parser takes ",," for a literal comma.
    forward = serve_cmd.replace(",", ",,")
    cpu = ["-accel", "kvm", "-cpu", "host"] if accel == "kvm" else \
        ["-accel", "tcg,thread=multi", "-cpu", "max,pauth-impdef=on"]
    return [
        "qemu-system-aarch64", "-M", "virt", *cpu, "-smp", str(cpus), "-m", str(memory_mb),
        "-display", "none", "-monitor", "none", "-serial", f"file:{serial}",
        "-kernel", str(guest.kernel), "-initrd", str(guest.initrd), "-append", CMDLINE,
        "-drive", f"file={disk},format=raw,if=none,id=disk,cache=unsafe",
        "-device", "virtio-blk-pci,drive=disk",
        "-netdev", f"user,id=net,restrict=on,hostfwd=tcp:127.0.0.1:{ssh_port}-{GUEST_IP}:22,"
                   f"guestfwd=tcp:{PROFILE_IP}:80-cmd:{forward}",
        # romfile= : no PXE boot ROM, so no ipxe-qemu package is needed; the kernel is given directly.
        "-device", f"virtio-net-pci,netdev=net,mac={GUEST_MAC},romfile=",
        "-device", "virtio-rng-pci",
        "-no-reboot",
    ]


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


# Checks --------------------------------------------------------------------------------------------


@dataclass
class Report:
    checks: list[tuple[str, bool, str]] = field(default_factory=list)
    timings: dict[str, float] = field(default_factory=dict)

    def add(self, name: str, ok: bool, detail: str = "") -> None:
        self.checks.append((name, ok, detail))
        print(f"{'ok  ' if ok else 'FAIL'} {name}{': ' + detail if detail else ''}", flush=True)

    @property
    def failed(self) -> list[str]:
        return [name for name, ok, _ in self.checks if not ok]


def check_failed_units(failed: list[str], allowed: dict[str, str] = ALLOWED_FAILED_UNITS) -> tuple[bool, str]:
    unexpected = sorted(set(failed) - set(allowed))
    allowed_hit = sorted(set(failed) & set(allowed))
    detail = "; ".join([*(f"{u} failed" for u in unexpected),
                        *(f"{u} failed, allowed: {allowed[u]}" for u in allowed_hit),
                        *(f"{u} is allowed to fail and did not" for u in sorted(set(allowed) - set(failed)))])
    return not unexpected, detail or "none failed"


def check_agent_result(result: dict, tag: str) -> list[str]:
    """What arcade-agent's first converge must have reached in the VM: the profile fetched over HTTP
    and validated with the agent's bundled schema, the release's apt source written, and the run
    stopped at `apt-get update`, since the guest has no route to the release's repository
    (docs/image.md#the-boot-test). Returns every way the result departs from that."""
    problems = []
    expect = {"profile": "fetched", "schema": "bundled", "release": tag, "profile_url_scheme": "http",
              "result": "failed"}
    for key, value in expect.items():
        if result.get(key) != value:
            problems.append(f"{key} is {result.get(key)!r}, not {value!r}")
    if APT_SOURCE not in result.get("changed", []):
        problems.append(f"{APT_SOURCE} was not written")
    errors = result.get("errors", [])
    expected = f"apt has no package index for {release_uri(tag)}"
    if len(errors) != 1 or not errors[0].startswith(expected):
        problems.append(f"errors are {errors!r}, not the one {expected!r}")
    return problems


def release_uri(tag: str) -> str:
    """The release's repository as the agent names it (docs/agent.md#packages)."""
    return f"https://github.com/mcurcio/arcade/releases/download/{tag}/"


def check_cloud_init(status: dict, allowed: dict[str, str] = ALLOWED_CLOUD_INIT_WARNINGS) -> tuple[list[str], list[str]]:
    """(problems, allowed warnings seen) in `cloud-init status --format json`."""
    problems, seen = [], []
    if status.get("status") != "done":
        problems.append(f"status is {status.get('status')!r}")
    if status.get("errors"):
        problems.append(f"errors: {status['errors']}")
    for level, messages in (status.get("recoverable_errors") or {}).items():
        for message in messages:
            reason = next((r for prefix, r in allowed.items() if message.startswith(prefix)), None)
            if level == "WARNING" and reason:
                seen.append(f"{message} (allowed: {reason})")
            else:
                problems.append(f"{level}: {message}")
    return problems, seen


class Vm:
    def __init__(self, argv: list[str], key: Path, port: int, work: Path):
        self.key, self.port, self.work = key, port, work
        self.log = (work / "qemu.log").open("wb")
        self.proc = subprocess.Popen(argv, stdout=self.log, stderr=subprocess.STDOUT, start_new_session=True)

    def alive(self) -> bool:
        return self.proc.poll() is None

    def ssh(self, command: str, timeout: float = 120) -> subprocess.CompletedProcess[str]:
        argv = ["ssh", "-i", str(self.key), "-p", str(self.port), "-o", "IdentitiesOnly=yes", "-o", "BatchMode=yes",
                "-o", "StrictHostKeyChecking=accept-new", "-o", f"UserKnownHostsFile={self.work / 'known_hosts'}",
                "-o", "ConnectTimeout=10", "-o", "LogLevel=ERROR", f"{USER}@127.0.0.1", command]
        try:
            return subprocess.run(argv, capture_output=True, text=True, timeout=timeout)
        except subprocess.TimeoutExpired as error:
            return subprocess.CompletedProcess(argv, 124, error.stdout or "", f"ssh timed out after {timeout} s")

    def stop(self) -> None:
        if self.alive():
            self.ssh("sudo systemctl poweroff", timeout=30)
            try:
                self.proc.wait(timeout=120)
            except subprocess.TimeoutExpired:
                os.killpg(self.proc.pid, signal.SIGTERM)
                self.proc.wait(timeout=30)
        self.log.close()


def wait_for(what: str, test: Callable[[], bool], vm: Vm, deadline: float, interval: float = 5,
             give_up: Callable[[], str | None] = lambda: None) -> None:
    """Returns once `test` holds; fails at the deadline, at once if the VM has stopped, or when
    `give_up` names a reason the wait cannot succeed any more."""
    while True:
        if test():
            return
        if not vm.alive():
            raise BootTestError(f"the VM stopped while waiting for {what} (qemu.log, serial.log)")
        reason = give_up()
        if reason:
            raise BootTestError(f"gave up waiting for {what}: {reason}")
        if time.monotonic() >= deadline:
            raise BootTestError(f"deadline passed while waiting for {what}")
        time.sleep(interval)


class LoginGrace:
    """Gives up on the login LOGIN_GRACE seconds after the serial console shows a login prompt: the
    boot has reached getty by then, so a login that still fails is a seed that was not applied, not a
    slow boot."""

    def __init__(self, serial: Path):
        self.serial, self.since = serial, 0.0

    def __call__(self) -> str | None:
        if not self.since:
            text = self.serial.read_bytes().decode("utf-8", "replace") if self.serial.exists() else ""
            if re.search(rf"^{re.escape(HOSTNAME)} login:", text, re.MULTILINE) or re.search(r"\slogin: *$", text):
                self.since = time.monotonic()
            return None
        if time.monotonic() - self.since > LOGIN_GRACE:
            return f"the serial console showed a login prompt {LOGIN_GRACE} s ago and the seeded user still cannot log in"
        return None


def remaining(deadline: float) -> float:
    return max(1.0, deadline - time.monotonic())


def run_checks(vm: Vm, report: Report, seed: Seed, root_bytes: int, serve_log: Path, serial: Path, deadline: float,
               started: float) -> None:
    def mark(name: str) -> None:
        report.timings[name] = round(time.monotonic() - started, 1)

    # The login: the injected user with the injected key, over the injected fixed address.
    wait_for("an SSH login as the seeded user", lambda: vm.ssh("true", timeout=30).returncode == 0, vm, deadline,
             give_up=LoginGrace(serial))
    mark("ssh login")
    who = vm.ssh("id -un; hostname; sudo -n true && echo sudo-ok").stdout.split()
    report.add("login with the seeded key", who[:1] == [USER], " ".join(who))
    report.add("hostname from user-data", who[1:2] == [HOSTNAME], " ".join(who[1:2]))
    report.add("passwordless sudo from user-data", who[2:3] == ["sudo-ok"])
    shadow = vm.ssh(f"sudo -n getent shadow {USER}").stdout.split(":")
    report.add("password hash from user-data", shadow[1:2] == [seed.password_hash])
    addresses = vm.ssh("ip -4 -o addr show").stdout
    report.add("fixed address from network-config", f"inet {GUEST_IP}/24" in addresses,
               " ".join(re.findall(r"inet (\S+)", addresses)))

    # cloud-init, waited for by cloud-init itself.
    vm.ssh(f"timeout {int(remaining(deadline))} cloud-init status --wait", timeout=remaining(deadline) + 30)
    mark("cloud-init done")
    status_text = vm.ssh("cloud-init status --format json").stdout
    try:
        problems, allowed = check_cloud_init(json.loads(status_text))
    except ValueError:
        problems, allowed = [f"cloud-init status printed {status_text!r}"], []
    report.add("cloud-init done without errors", not problems, "; ".join(problems + allowed))
    frontend = vm.ssh("getent passwd arcade").stdout.strip()
    report.add("frontend user untouched by cloud-init", frontend == FRONTEND_USER, frontend)
    source = vm.ssh("cloud-init query subplatform").stdout.strip()
    report.add("seeded from the boot partition", "/boot/firmware" in source, source)

    # systemd: the boot finished, and nothing failed that is not allowed to.
    state = vm.ssh(f"timeout {int(remaining(deadline))} systemctl is-system-running --wait",
                   timeout=remaining(deadline) + 30).stdout.strip()
    mark("boot finished")
    failed = vm.ssh("systemctl list-units --failed --plain --no-legend --full").stdout.split("\n")
    failed_units = [line.split()[0] for line in failed if line.strip()]
    ok, detail = check_failed_units(failed_units)
    report.add("no failed units", ok and state in ("running", "degraded"), f"system {state}; {detail}")

    # arcade-growfs grew the root into the rest of the disk.
    size = vm.ssh("df -B1 --output=size / | tail -1").stdout.strip()
    stamp = vm.ssh("test -n \"$(ls -A /var/lib/arcade-growfs 2>/dev/null)\" && echo stamped").stdout.strip()
    grown = size.isdigit() and int(size) > root_bytes
    report.add("root grown by arcade-growfs", grown and stamp == "stamped", f"{size} bytes, flashed {root_bytes}")

    # arcade-agent: its units, then its first converge (30 s after boot) against the served profile.
    enabled = vm.ssh("systemctl is-enabled " + " ".join(AGENT_UNITS_ENABLED)).stdout.split()
    report.add("arcade-agent's units enabled", enabled == ["enabled"] * len(AGENT_UNITS_ENABLED),
               " ".join(f"{u}={s}" for u, s in zip(AGENT_UNITS_ENABLED, enabled)))
    wait_for("arcade-agent's first result", lambda: vm.ssh(f"test -s {AGENT_RESULT}", timeout=30).returncode == 0,
             vm, deadline)
    mark("agent result")
    text = vm.ssh(f"cat {AGENT_RESULT}").stdout
    try:
        problems = check_agent_result(json.loads(text), seed.tag)
    except ValueError:
        problems = [f"{AGENT_RESULT} is {text!r}"]
    report.add("arcade-agent's first converge", not problems, "; ".join(problems) or text.strip())
    requests = serve_log.read_text() if serve_log.exists() else ""
    report.add("the guest fetched the profile", "GET /profile.json 200" in requests, requests.strip()[-200:])
    sources = vm.ssh(f"cat {APT_SOURCE}").stdout
    report.add("apt source names the image's release", f"URIs: {release_uri(seed.tag)}" in sources)
    # Until a converge succeeds, tty1 says the cabinet is setting itself up (docs/agent.md#the-first-boot-message).
    message = vm.ssh("systemctl is-active arcade-setup-message.service").stdout.strip()
    report.add("setup message still shown", message == "active", message)


POSTMORTEM_FILES = ("/var/log/cloud-init.log", "/var/log/cloud-init-output.log", AGENT_RESULT, APT_SOURCE)


def postmortem(disk: Path, root_offset: int, out: Path) -> None:
    """The guest's logs, read from its stopped disk with debugfs and journalctl, so a failure's
    artifact holds them even when nobody could log in."""
    source = f"{disk}?offset={root_offset}"
    logs = out / "guest"
    logs.mkdir(exist_ok=True)
    for path in POSTMORTEM_FILES:
        result = subprocess.run(["debugfs", "-R", f"cat {path}", source], capture_output=True)
        (logs / Path(path).name).write_bytes(result.stdout)
    journal = out / "work" / "journal"
    shutil.rmtree(journal, ignore_errors=True)
    journal.mkdir(parents=True)
    subprocess.run(["debugfs", "-R", f"rdump /var/log/journal {journal}", source], capture_output=True)
    with (logs / "journal.txt").open("wb") as f:
        subprocess.run(["journalctl", "-D", str(journal / "journal"), "--no-pager", "-o", "short-monotonic"],
                       stdout=f, stderr=subprocess.STDOUT)


def run(args: argparse.Namespace) -> int:
    started = time.monotonic()
    out = args.out.resolve()
    work = out / "work"
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir(parents=True)
    cache = (args.cache or out / "cache").resolve()
    report = Report()
    accel = pick_accel(args.accel)
    print(f"accelerator: {accel} (host {platform.machine()}, /dev/kvm {'present' if os.path.exists('/dev/kvm') else 'absent'})",
          flush=True)

    guest = build_guest(load_pins(), cache, work)
    report.timings["guest ready"] = round(time.monotonic() - started, 1)
    key, public_key = make_key(work)
    seed = Seed(public_key=public_key, password_hash=make_password_hash(), tag=args.tag)
    disk = work / "disk.img"
    root_offset, root_bytes = prepare_disk(args.image.resolve(), disk, seed, work)
    served = work / "served"
    served.mkdir()
    (served / "profile.json").write_text(json.dumps(test_profile(args.tag), indent=2) + "\n")
    serve_log = out / "http.log"
    serve_cmd = shlex.join([sys.executable, "-I", str(Path(__file__).resolve()), "serve", "--root", str(served),
                            "--log", str(serve_log)])
    serial = out / "serial.log"
    port = free_port()
    argv = qemu_argv(accel, guest, disk, serial, port, serve_cmd, cpus=max(2, min(4, os.cpu_count() or 2)))
    print(shlex.join(argv), flush=True)
    report.timings["disk ready"] = round(time.monotonic() - started, 1)
    vm = Vm(argv, key, port, work)
    booted = time.monotonic()
    deadline = booted + args.deadline
    try:
        run_checks(vm, report, seed, root_bytes, serve_log, serial, deadline, booted)
    except BootTestError as error:
        report.add("boot test finished", False, str(error))
    finally:
        vm.stop()
        shutil.copyfile(work / "qemu.log", out / "qemu.log")
        if report.failed:
            postmortem(disk, root_offset, out)
    report.timings["total"] = round(time.monotonic() - started, 1)
    write_summary(out, report, accel, guest)
    return 1 if report.failed else 0


def write_summary(out: Path, report: Report, accel: str, guest: Guest) -> None:
    lines = [f"Guest kernel {guest.kver}, accelerator {accel}.", "", "| Check | Result |", "|---|---|"]
    for name, ok, detail in report.checks:
        lines.append(f"| {name} | {'ok' if ok else 'FAILED'}{': ' + detail.replace('|', '/') if detail else ''} |")
    lines += ["", "Seconds from QEMU's start (preparation: from the test's start): "
              + ", ".join(f"{k} {v}" for k, v in report.timings.items()), ""]
    (out / "summary.md").write_text("\n".join(lines))
    (out / "report.json").write_text(json.dumps(
        {"accel": accel, "kernel": guest.kver, "timings": report.timings,
         "checks": [{"name": n, "ok": ok, "detail": d} for n, ok, d in report.checks]}, indent=2) + "\n")


# serve: one HTTP exchange --------------------------------------------------------------------------


def serve(root: Path, log: Path, stdin: BinaryIO, stdout: BinaryIO) -> None:
    """Answers one HTTP GET on stdin/stdout from the files directly in `root`, and logs it. QEMU runs
    it once per connection the guest opens to PROFILE_IP."""
    head = b""
    while b"\r\n\r\n" not in head and len(head) < 65536:
        chunk = stdin.read1(4096) if hasattr(stdin, "read1") else stdin.read(4096)
        if not chunk:
            break
        head += chunk
    line = head.split(b"\r\n", 1)[0].decode("latin-1")
    parts = line.split()
    status, body = 400, b"bad request\n"
    if len(parts) == 3 and parts[0] == "GET":
        name = parts[1].lstrip("/")
        path = root / name
        if re.fullmatch(r"[A-Za-z0-9._-]+", name) and path.is_file():
            status, body = 200, path.read_bytes()
        else:
            status, body = 404, b"not found\n"
    reason = {200: "OK", 400: "Bad Request", 404: "Not Found"}[status]
    stdout.write(f"HTTP/1.1 {status} {reason}\r\nContent-Type: application/json\r\nContent-Length: {len(body)}\r\n"
                 f"Connection: close\r\n\r\n".encode() + body)
    stdout.flush()
    with log.open("a") as f:
        f.write(f"{' '.join(parts[:2])} {status}\n")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("run")
    p.add_argument("--image", type=Path, required=True, help="arcade-base-<version>.img or .img.xz")
    p.add_argument("--tag", required=True, help="the image's release tag, which the test profile names")
    p.add_argument("--out", type=Path, required=True, help="where the logs and the report go")
    p.add_argument("--cache", type=Path, help="where the pinned packages are kept (default: <out>/cache)")
    p.add_argument("--accel", choices=("auto", "kvm", "tcg"), default="auto")
    p.add_argument("--deadline", type=float, default=1500, help="seconds from QEMU's start for every wait")
    p = sub.add_parser("serve")
    p.add_argument("--root", type=Path, required=True)
    p.add_argument("--log", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "serve":
            serve(args.root, args.log, sys.stdin.buffer, sys.stdout.buffer)
            return 0
        return run(args)
    except (BootTestError, OSError, subprocess.CalledProcessError) as error:
        print(f"boottest.py: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
