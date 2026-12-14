"""The boot test's own logic (image/tests/boot/boottest.py), without QEMU: pins, the initramfs, the
seed and how each check reads what the guest says (docs/image.md#the-boot-test)."""

from __future__ import annotations

import importlib.util
import io
import json
import re
import struct
import sys
import tempfile
import unittest
from pathlib import Path

IMAGE = Path(__file__).resolve().parent.parent
REPO = IMAGE.parent

spec = importlib.util.spec_from_file_location("boottest", IMAGE / "tests" / "boot" / "boottest.py")
bt = importlib.util.module_from_spec(spec)
sys.modules["boottest"] = bt  # dataclasses look their module up
spec.loader.exec_module(bt)

TAG = "v0.1.0-pr.c0123456789ab"
# What arcade-agent's first converge wrote in the VM, as boot test runs saw it.
AGENT_RESULT = {
    "agent": "arcade-agent", "changed": ["/etc/apt/sources.list.d/arcade.sources"],
    "errors": [f"apt has no package index for https://github.com/mcurcio/arcade/releases/download/{TAG}/; "
               "did apt-get update fail?"],
    "frontend": "absent", "profile": "fetched", "profile_url_scheme": "file", "release": TAG, "result": "failed",
    "schema": "bundled", "seconds": 11.2, "warnings": [],
}


def read_cpio(data: bytes) -> dict[str, tuple[int, bytes]]:
    entries, offset = {}, 0
    while True:
        assert data[offset:offset + 6] == b"070701"
        fields = [int(data[offset + 6 + 8 * i:offset + 14 + 8 * i], 16) for i in range(13)]
        mode, size, namesize = fields[1], fields[6], fields[11]
        name_at = offset + 110
        name = data[name_at:name_at + namesize - 1].decode()
        body_at = name_at + namesize + (-(110 + namesize) % 4)
        if name == "TRAILER!!!":
            return entries
        entries[name] = (mode, data[body_at:body_at + size])
        offset = body_at + size + (-size % 4)


class PinsTest(unittest.TestCase):
    def test_pins_are_snapshot_paths_with_hashes(self) -> None:
        pins = bt.load_pins()
        self.assertIn("-arm64-16k-", pins["packages"]["kernel"]["path"])  # the image's ext4 has 16 KiB blocks

    def test_a_pin_without_a_hash_is_refused(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "pins.json"
            pins = json.loads(bt.PINS.read_text())
            pins["packages"]["busybox"]["sha256"] = ""
            path.write_text(json.dumps(pins))
            with self.assertRaises(bt.BootTestError):
                bt.load_pins(path)

    def test_a_download_with_other_bytes_is_refused(self) -> None:
        def opener(url, timeout):
            return io.BytesIO(b"not the pinned package")

        with tempfile.TemporaryDirectory() as tmp, self.assertRaisesRegex(bt.BootTestError, "SHA-256"):
            bt.fetch_package(bt.load_pins(), "busybox", Path(tmp), opener=opener)


class InitramfsTest(unittest.TestCase):
    DEP = ("kernel/fs/ext4/ext4.ko.xz: kernel/fs/mbcache.ko.xz kernel/fs/jbd2/jbd2.ko.xz kernel/lib/crc16.ko.xz\n"
           "kernel/fs/mbcache.ko.xz:\nkernel/fs/jbd2/jbd2.ko.xz:\nkernel/lib/crc16.ko.xz:\n"
           "kernel/drivers/block/virtio_blk.ko.xz:\nkernel/crypto/crc32c_generic.ko.xz:\n")

    def test_dependencies_load_first_and_once(self) -> None:
        order = bt.module_order(self.DEP, ("virtio_blk", "crc32c_generic", "ext4"))
        self.assertEqual(order, ["kernel/drivers/block/virtio_blk.ko.xz", "kernel/crypto/crc32c_generic.ko.xz",
                                 "kernel/lib/crc16.ko.xz", "kernel/fs/jbd2/jbd2.ko.xz", "kernel/fs/mbcache.ko.xz",
                                 "kernel/fs/ext4/ext4.ko.xz"])
        self.assertEqual(len(bt.module_order(self.DEP, ("ext4", "ext4"))), 4)

    def test_a_missing_module_is_named(self) -> None:
        with self.assertRaisesRegex(bt.BootTestError, "virtio_net"):
            bt.module_order(self.DEP, ("virtio_net",))

    def test_cpio_is_newc_and_deterministic(self) -> None:
        entries = [("init", 0o100755, b"#!/bin/sh\n"), ("bin", 0o40755, b""), ("bin/sh", 0o120777, b"busybox")]
        a, b = io.BytesIO(), io.BytesIO()
        bt.cpio_newc(entries, a)
        bt.cpio_newc(list(reversed(entries)), b)
        self.assertEqual(a.getvalue(), b.getvalue())
        self.assertEqual(len(a.getvalue()) % 4, 0)
        parsed = read_cpio(a.getvalue())
        self.assertEqual(parsed["init"], (0o100755, b"#!/bin/sh\n"))
        self.assertEqual(parsed["bin/sh"], (0o120777, b"busybox"))

    def test_init_mounts_the_root_read_only_and_hands_over_to_the_images_systemd(self) -> None:
        init = bt.INIT.read_text()
        self.assertIn(f"[ ! -b {bt.ROOT_DEVICE} ]", init)
        self.assertIn("-o ro", init)
        self.assertIn("exec switch_root /root /sbin/init", init)


class DiskTest(unittest.TestCase):
    def mbr(self, *parts: tuple[int, int, int]) -> bytes:
        table = b"".join(struct.pack("<B3sB3sII", 0, b"\0\0\0", t, b"\0\0\0", s, n) for t, s, n in parts)
        return b"\0" * 446 + table.ljust(64, b"\0") + b"\x55\xaa"

    def test_partitions(self) -> None:
        head = self.mbr((0x0C, 16384, 1048576), (0x83, 1064960, 2490368))
        self.assertEqual(bt.mbr_partitions(head), [(16384 * 512, 1048576 * 512), (1064960 * 512, 2490368 * 512)])
        with self.assertRaises(bt.BootTestError):
            bt.mbr_partitions(b"\0" * 512)


class SeedTest(unittest.TestCase):
    def test_user_data_is_the_runbooks(self) -> None:
        # The owner's user-data from docs/runbook-first-flash.md, with the test's values put in.
        runbook = (REPO / "docs/runbook-first-flash.md").read_text()
        block = re.search(r"```yaml\n(#cloud-config\n.*?)```", runbook, re.DOTALL).group(1)
        filled = (block.replace("hostname: arcade", f"hostname: {bt.HOSTNAME}")
                  .replace("name: admin", f"name: {bt.USER}")
                  .replace("$6$REPLACE-with-the-hash", "$6$salt$hash")
                  .replace("ssh-ed25519 AAAA...REPLACE admin@example", "ssh-ed25519 AAAAkey tester@boot-test"))
        self.assertEqual(bt.user_data("ssh-ed25519 AAAAkey tester@boot-test", "$6$salt$hash"), filled)

    def test_the_seed_is_what_the_owner_writes_and_the_rest_is_as_shipped(self) -> None:
        # The runbook's defaults: network-config and arcade.conf stay as the image ships them, and
        # arcade.conf's default reads profile.json from the boot partition.
        seed = bt.Seed(public_key="k", password_hash="h", tag=TAG)
        self.assertEqual(set(seed.files), {"user-data", "profile.json"})
        self.assertEqual(json.loads(seed.files["profile.json"]), bt.test_profile(TAG))
        conf = (IMAGE / "boot-templates/arcade.conf").read_text()
        self.assertIn(f"profile=file://{bt.PROFILE_PATH}\n", conf)
        network = (IMAGE / "boot-templates/network-config").read_text()
        self.assertEqual([line for line in network.splitlines() if line.strip() and not line.startswith("#")], [])

    def test_the_test_profile_validates_with_the_agents_bundled_schema(self) -> None:
        sys.path.insert(0, str(REPO / "agent"))
        try:
            from arcade_agent import profile
        finally:
            sys.path.remove(str(REPO / "agent"))
        doc = bt.test_profile(TAG)
        self.assertEqual(profile.validate(doc, profile.bundled_schema_text()), [])
        self.assertNotRegex(json.dumps(doc), r"[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+")  # generic values only


class ChecksTest(unittest.TestCase):
    def test_the_agent_result_seen_in_the_vm_passes(self) -> None:
        self.assertEqual(bt.check_agent_result(AGENT_RESULT, TAG), [])

    def test_any_other_agent_result_fails(self) -> None:
        for key, value in (("profile", "last-good"), ("schema", "release"), ("release", "v0.1.0"),
                           ("errors", ["profile not loaded: timed out"]), ("changed", [])):
            with self.subTest(key):
                self.assertTrue(bt.check_agent_result({**AGENT_RESULT, key: value}, TAG))
        self.assertTrue(bt.check_agent_result({**AGENT_RESULT, "errors": AGENT_RESULT["errors"] * 2}, TAG))

    def test_cloud_init(self) -> None:
        allowed = ("Could not find module named cc_netplan_nm_patch (searched ['cc_netplan_nm_patch', "
                   "'cloudinit.config.cc_netplan_nm_patch'])")
        problems, seen = bt.check_cloud_init({"status": "done", "errors": [],
                                              "recoverable_errors": {"WARNING": [allowed]}})
        self.assertEqual((problems, len(seen)), ([], 1))
        problems, _ = bt.check_cloud_init({"status": "error", "errors": ["x"],
                                           "recoverable_errors": {"WARNING": ["other"], "ERROR": [allowed]}})
        self.assertEqual(len(problems), 4)

    def test_a_cloud_init_warning_is_allowed_only_whole(self) -> None:
        allowed = next(iter(bt.ALLOWED_CLOUD_INIT_WARNINGS))
        for message in (allowed + "; and something else", allowed[:40], "x" + allowed):
            with self.subTest(message):
                problems, _ = bt.check_cloud_init({"status": "done", "recoverable_errors": {"WARNING": [message]}})
                self.assertEqual(len(problems), 1)

    SHOW = ("Id=ssh.service\nNRestarts=0\n\nId=arcade-agent.service\nNRestarts=1\n\n"
            "Id=NetworkManager.service\nNRestarts=0\n")

    def test_restarts(self) -> None:
        problems, seen = bt.check_restarts(self.SHOW, ["arcade-agent.service"])
        self.assertEqual(problems, [])
        self.assertEqual(len(seen), 2)
        problems, _ = bt.check_restarts(self.SHOW.replace("ssh.service\nNRestarts=0", "ssh.service\nNRestarts=3"),
                                        ["cloud-final.service"])
        self.assertEqual(problems, ["ssh.service restarted 3 times", "cloud-final.service is stuck activating"])
        self.assertTrue(bt.check_restarts("", [])[0])  # systemctl printed nothing: nothing was checked

    # The guest's `apt-get update` of the agent's source, as boot test runs saw it.
    APT_RESOLVE = (
        f"Err:1 https://github.com/mcurcio/arcade/releases/download/{TAG} ./ InRelease\n"
        "  Temporary failure resolving 'github.com'\n"
        "Reading package lists...\n"
        f"W: Failed to fetch https://github.com/mcurcio/arcade/releases/download/{TAG}/./InRelease  "
        "Temporary failure resolving 'github.com'\n"
        "W: Some index files failed to download. They have been ignored, or old ones used instead.\n"
        "exit 0\n"
    )

    def test_apt_may_fail_only_at_name_resolution(self) -> None:
        self.assertEqual(bt.check_apt_update(self.APT_RESOLVE), [])
        uri = f"https://github.com/mcurcio/arcade/releases/download/{TAG}/./InRelease"
        for output in (
            "exit 0\n",
            f"W: Failed to fetch {uri}  Certificate verification failed: The certificate is NOT trusted.\n",
            self.APT_RESOLVE + "W: GPG error: x: The following signatures couldn't be verified because the public "
            "key is not available: NO_PUBKEY 0123456789ABCDEF\n",
            self.APT_RESOLVE + "E: The repository 'x ./ Release' is not signed.\n",
            self.APT_RESOLVE + "E: Conflicting values set for option Signed-By regarding source x\n",
            self.APT_RESOLVE + "E: Malformed entry 3 in sources file /etc/apt/sources.list.d/arcade.sources\n",
            self.APT_RESOLVE + f"W: Failed to fetch {uri}  404  Not Found\n",
        ):
            with self.subTest(output):
                self.assertTrue(bt.check_apt_update(output))

    def test_failed_units(self) -> None:
        ok, detail = bt.check_failed_units(["rpi-eeprom-update.service"])
        self.assertTrue(ok)
        self.assertIn("allowed", detail)
        ok, detail = bt.check_failed_units(["rpi-eeprom-update.service", "ssh.service"])
        self.assertFalse(ok)
        self.assertIn("ssh.service failed", detail)
        self.assertIn("did not", bt.check_failed_units([])[1])

    def test_every_allowance_has_a_reason(self) -> None:
        for reason in [*bt.ALLOWED_FAILED_UNITS.values(), *bt.ALLOWED_CLOUD_INIT_WARNINGS.values(),
                       *bt.ALLOWED_RESTARTING.values()]:
            self.assertGreater(len(reason), 30)


class OutputsTest(unittest.TestCase):
    def test_a_run_starts_from_an_empty_out(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            for name in ("serial.log", "summary.md", "report.json", "guest/journal.txt", "work/disk.img"):
                (out / name).parent.mkdir(exist_ok=True)
                (out / name).write_text("from an earlier run")
            (out / "cache").mkdir()
            bt.clear_outputs(out)
            self.assertEqual(sorted(p.name for p in out.iterdir()), ["cache"])


class QemuTest(unittest.TestCase):
    def test_argv(self) -> None:
        guest = bt.Guest(kernel=Path("/k"), initrd=Path("/i"), kver="6.12")
        argv = bt.qemu_argv("tcg", guest, Path("/d.img"), Path("/s.log"), 2222, cpus=4)
        netdev = argv[argv.index("-netdev") + 1]
        # QEMU's DHCP gives its first client 10.0.2.15; restrict=on leaves the guest only the SSH forward.
        self.assertEqual(netdev, "user,id=net,restrict=on,hostfwd=tcp:127.0.0.1:2222-10.0.2.15:22")
        self.assertIn("max,pauth-impdef=on", argv)
        self.assertIn("host", bt.qemu_argv("kvm", guest, Path("/d"), Path("/s"), 1, cpus=2))

    def test_kvm_only_where_it_can_run_the_guest(self) -> None:
        self.assertIn(bt.pick_accel("auto"), ("kvm", "tcg"))
        self.assertEqual(bt.pick_accel("tcg"), "tcg")


if __name__ == "__main__":
    unittest.main()
