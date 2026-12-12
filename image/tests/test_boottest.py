"""The boot test's own logic (image/tests/boot/boottest.py), without QEMU: pins, the initramfs, the
seed, the HTTP answer and how each check reads what the guest says (docs/image.md#the-boot-test)."""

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
    "frontend": "absent", "profile": "fetched", "profile_url_scheme": "http", "release": TAG, "result": "failed",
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

    def test_network_config_sets_a_fixed_address_by_mac(self) -> None:
        self.assertIn(f'macaddress: "{bt.GUEST_MAC}"', bt.NETWORK_CONFIG)
        self.assertIn(f"addresses: [{bt.GUEST_IP}/24]", bt.NETWORK_CONFIG)

    def test_seed_points_the_agent_at_the_served_profile(self) -> None:
        seed = bt.Seed(public_key="k", password_hash="h", tag=TAG)
        self.assertEqual(seed.files["arcade.conf"], f"profile={bt.PROFILE_URL}\n")
        self.assertEqual(set(seed.files), {"user-data", "network-config", "arcade.conf"})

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
        allowed = "Could not find module named cc_netplan_nm_patch (searched [...])"
        problems, seen = bt.check_cloud_init({"status": "done", "errors": [],
                                              "recoverable_errors": {"WARNING": [allowed]}})
        self.assertEqual((problems, len(seen)), ([], 1))
        problems, _ = bt.check_cloud_init({"status": "error", "errors": ["x"],
                                           "recoverable_errors": {"WARNING": ["other"], "ERROR": [allowed]}})
        self.assertEqual(len(problems), 4)

    def test_failed_units(self) -> None:
        ok, detail = bt.check_failed_units(["rpi-eeprom-update.service"])
        self.assertTrue(ok)
        self.assertIn("allowed", detail)
        ok, detail = bt.check_failed_units(["rpi-eeprom-update.service", "ssh.service"])
        self.assertFalse(ok)
        self.assertIn("ssh.service failed", detail)
        self.assertIn("did not", bt.check_failed_units([])[1])

    def test_every_allowance_has_a_reason(self) -> None:
        for reason in [*bt.ALLOWED_FAILED_UNITS.values(), *bt.ALLOWED_CLOUD_INIT_WARNINGS.values()]:
            self.assertGreater(len(reason), 30)


class ServeTest(unittest.TestCase):
    def exchange(self, request: bytes) -> tuple[bytes, str]:
        with tempfile.TemporaryDirectory() as tmp:
            root, log = Path(tmp) / "served", Path(tmp) / "http.log"
            root.mkdir()
            (root / "profile.json").write_text('{"release": "v0.1.0"}\n')
            (Path(tmp) / "secret").write_text("x")
            out = io.BytesIO()
            bt.serve(root, log, io.BytesIO(request), out)
            return out.getvalue(), log.read_text()

    def test_get(self) -> None:
        body, log = self.exchange(b"GET /profile.json HTTP/1.1\r\nHost: 10.0.2.100\r\n\r\n")
        self.assertTrue(body.startswith(b"HTTP/1.1 200 OK\r\n"))
        self.assertTrue(body.endswith(b'{"release": "v0.1.0"}\n'))
        self.assertEqual(log, "GET /profile.json 200\n")

    def test_only_files_in_the_root(self) -> None:
        self.assertIn(b" 404 ", self.exchange(b"GET /../secret HTTP/1.1\r\n\r\n")[0])
        self.assertIn(b" 400 ", self.exchange(b"POST /profile.json HTTP/1.1\r\n\r\n")[0])


class QemuTest(unittest.TestCase):
    def test_argv(self) -> None:
        guest = bt.Guest(kernel=Path("/k"), initrd=Path("/i"), kver="6.12")
        argv = bt.qemu_argv("tcg", guest, Path("/d.img"), Path("/s.log"), 2222, "serve --x a,b", cpus=4)
        netdev = argv[argv.index("-netdev") + 1]
        self.assertIn("restrict=on", netdev)
        self.assertIn(f"hostfwd=tcp:127.0.0.1:2222-{bt.GUEST_IP}:22", netdev)
        self.assertTrue(netdev.endswith("cmd:serve --x a,,b"))
        self.assertIn("max,pauth-impdef=on", argv)
        self.assertIn("host", bt.qemu_argv("kvm", guest, Path("/d"), Path("/s"), 1, "c", cpus=2))

    def test_kvm_only_where_it_can_run_the_guest(self) -> None:
        self.assertIn(bt.pick_accel("auto"), ("kvm", "tcg"))
        self.assertEqual(bt.pick_accel("tcg"), "tcg")


if __name__ == "__main__":
    unittest.main()
