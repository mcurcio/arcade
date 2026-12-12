"""Tests for image/imagecheck.py and the boot templates (standard library only, no root, no arm64)."""

from __future__ import annotations

import base64
import contextlib
import io
import importlib.util
import json
import re
import sys
import subprocess
import tempfile
import textwrap
import unittest
from pathlib import Path

IMAGE = Path(__file__).resolve().parent.parent
REPO = IMAGE.parent
TEMPLATES = IMAGE / "boot-templates"

spec = importlib.util.spec_from_file_location("imagecheck", IMAGE / "imagecheck.py")
ic = importlib.util.module_from_spec(spec)
sys.modules["imagecheck"] = ic  # dataclasses look their module up
spec.loader.exec_module(ic)

# A public-key packet header and some bytes: enough for the checks, which compare and sniff bytes.
KEY = bytes([0x99, 0x01, 0x0D]) + bytes(range(64))
RELEASE = "v0.1.0-pr.12.34"
DEBIAN = "0.1.0~pr12.34"
SFDISK = {
    "partitiontable": {
        "label": "dos",
        "id": "0xabcd1234",
        "partitions": [
            {"node": "x.img1", "start": 16384, "size": 1048576, "type": "c", "bootable": True},
            {"node": "x.img2", "start": 1064960, "size": 4194304, "type": "83"},
        ],
    }
}


def armor(data: bytes, headers: str = "Comment: test\n") -> str:
    b64 = base64.b64encode(data).decode()
    lines = "\n".join(b64[i : i + 64] for i in range(0, len(b64), 64))
    checksum = base64.b64encode(ic.crc24(data).to_bytes(3, "big")).decode()
    return f"-----BEGIN PGP PUBLIC KEY BLOCK-----\n{headers}\n{lines}\n={checksum}\n-----END PGP PUBLIC KEY BLOCK-----\n"


def write(root: Path, rel: str, content: str | bytes = "") -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(content, bytes):
        path.write_bytes(content)
    else:
        path.write_text(content)
    return path


def make_boot(boot: Path) -> None:
    for name in ("kernel_2712.img", "bcm2712-rpi-5-b.dtb"):
        write(boot, name, b"\0")
    write(boot, "cmdline.txt", "console=tty1 root=PARTUUID=abcd1234-02 rootwait\n")
    write(boot, "config.txt", "# Assembled\narm_boost=1\n\n[cm5]\ndtoverlay=dwc2\n[all]\n\n# arcade\ninclude arcade.txt\n")
    write(boot, "arcade.txt")
    for name in ("arcade.conf", "user-data", "meta-data", "network-config", "profile.json.example"):
        write(boot, name, (TEMPLATES / name).read_text())
    # What the layer does: the starter profile names the image's own release.
    example = (TEMPLATES / "profile.json.example").read_text()
    write(boot, "profile.json.example", re.sub(r'"release": "[^"]*"', f'"release": "{RELEASE}"', example))


def make_root(root: Path) -> None:
    status = []
    for package in (*ic.REQUIRED_PACKAGES, "linux-image-6.18.65+rpt-rpi-2712"):
        status.append(f"Package: {package}\nStatus: install ok installed\nVersion: 1.0\n")
    status.append(f"Package: arcade-agent\nStatus: install ok installed\nVersion: {DEBIAN}\nDescription: x\n more\n")
    status.append("Package: removed-thing\nStatus: deinstall ok config-files\nVersion: 1\n")
    write(root, "var/lib/dpkg/status", "\n".join(status))
    write(
        root,
        "etc/cloud/cloud.cfg.d/99_raspberry-pi.cfg",
        "datasource_list: [ NoCloud, None ]\ndatasource:\n  NoCloud:\n    seedfrom: file:///boot/firmware\n",
    )
    # The file the arcade-base layer installs, as it is.
    write(root, ic.ARCADE_CLOUD_CFG, (REPO / "image/files/99_zz-arcade.cfg").read_text())
    write(root, "usr/lib/modules/6.18.65+rpt-rpi-2712/modules.dep", "kernel/x.ko.xz:\n")
    wants = root / "etc/systemd/system/multi-user.target.wants"
    wants.mkdir(parents=True)
    for unit in ("cloud-init.target", "NetworkManager.service", "ssh.service", "arcade-growfs.service"):
        (wants / unit).symlink_to(f"/usr/lib/systemd/system/{unit}")
    timers = root / "etc/systemd/system/timers.target.wants"
    timers.mkdir(parents=True)
    for unit in ("arcade-agent.timer", "arcade-agent-boot.timer"):
        (timers / unit).symlink_to(f"/usr/lib/systemd/system/{unit}")
    write(root, "etc/ssh/sshd_config", "")
    write(root, "etc/shadow", "root:*:20000:0:99999:7:::\narcade:!:20000:0:99999:7:::\nsshd:!*:20000::::::\n")
    write(
        root,
        "etc/passwd",
        "root:x:0:0:root:/root:/bin/bash\nnobody:x:65534:65534:nobody:/nonexistent:/usr/sbin/nologin\n"
        "arcade:x:1000:1000:,,,:/home/arcade:/bin/bash\n",
    )
    write(root, "etc/group", "sudo:x:27:\nvideo:x:44:arcade\n")
    write(root, "etc/sudoers.d/README", "# drop-ins\n")
    write(root, "home/arcade/.ssh/authorized_keys")
    write(root, ic.KEYRING_PATH, KEY)
    write(root, "etc/apt/sources.list.d/debian.sources", "URIs: http://deb.debian.org/debian\n")
    write(root, "etc/hostname", "arcade\n")


class VersionTest(unittest.TestCase):
    def test_release_maps_to_file_and_debian_versions(self) -> None:
        self.assertEqual(ic.parse_version("v1.4.0"), ic.Version("v1.4.0", "1.4.0", "1.4.0"))
        self.assertEqual(ic.parse_version("0.1.0-pr.12.34"), ic.Version(RELEASE, "0.1.0-pr.12.34", DEBIAN))
        self.assertEqual(
            ic.parse_version("v0.1.0-pr.c0123456789ab"),
            ic.Version("v0.1.0-pr.c0123456789ab", "0.1.0-pr.c0123456789ab", "0.1.0~prc0123456789ab"),
        )

    def test_preview_sorts_below_its_release(self) -> None:
        # dpkg orders ~ before anything, the rule docs/profile.md#release-tags-and-package-versions relies on.
        self.assertIn("~", ic.parse_version(RELEASE).debian)

    def test_not_a_release_is_refused(self) -> None:
        for bad in ("1.4", "v01.4.0", "v1.4.0-rc1", "v0.1.0-pr.0.3", "latest", "v1.4.0 ", "v0.1.0-pr.c0123"):
            with self.subTest(bad=bad), self.assertRaises(ic.CheckError):
                ic.parse_version(bad)

    def test_rule_comes_from_the_schema(self) -> None:
        schema = json.loads((REPO / "schema/profile.schema.json").read_text())
        self.assertEqual(ic.release_pattern().pattern, schema["properties"]["release"]["pattern"])


class ArtifactTest(unittest.TestCase):
    def test_binary_key_is_taken_as_is(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            write(Path(tmp), "arcade-archive-keyring.gpg", KEY)
            write(Path(tmp), "arcade-archive-keyring.asc", armor(KEY))
            self.assertEqual(ic.pick_keyring(Path(tmp)), KEY)

    def test_armored_key_alone_is_dearmored(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            write(Path(tmp), "key.asc", armor(KEY))
            self.assertEqual(ic.pick_keyring(Path(tmp)), KEY)

    def test_armored_key_named_gpg_is_dearmored(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            write(Path(tmp), "key.gpg", armor(KEY, headers=""))
            self.assertEqual(ic.pick_keyring(Path(tmp)), KEY)

    def test_bad_checksum_is_refused(self) -> None:
        text = armor(KEY)
        broken = re.sub(r"^=....$", "=AAAA", text, flags=re.M)
        with self.assertRaises(ic.CheckError):
            ic.dearmor(broken)

    def test_two_keys_or_none_are_refused(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ic.CheckError):
                ic.pick_keyring(Path(tmp))
            write(Path(tmp), "a.gpg", KEY)
            write(Path(tmp), "b.gpg", KEY)
            with self.assertRaises(ic.CheckError):
                ic.pick_keyring(Path(tmp))

    def test_one_agent_deb(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ic.CheckError):
                ic.pick_agent_deb(Path(tmp))
            deb = write(Path(tmp), f"arcade-agent_{DEBIAN}_all.deb", b"!<arch>")
            write(Path(tmp), "other_1_all.deb", b"!<arch>")
            self.assertEqual(ic.pick_agent_deb(Path(tmp)), deb)


class TemplateTest(unittest.TestCase):
    def test_arcade_conf_is_the_default_profile_url(self) -> None:
        self.assertEqual(ic.active_lines((TEMPLATES / "arcade.conf").read_text()), [ic.DEFAULT_PROFILE_LINE])

    def test_user_data_and_network_config_set_nothing_as_shipped(self) -> None:
        user_data = (TEMPLATES / "user-data").read_text()
        self.assertTrue(user_data.startswith("#cloud-config\n"))
        self.assertEqual(ic.active_lines(user_data), [])
        self.assertEqual(ic.active_lines((TEMPLATES / "network-config").read_text()), [])

    def test_meta_data_names_an_instance(self) -> None:
        lines = ic.active_lines((TEMPLATES / "meta-data").read_text())
        self.assertIn("dsmode: local", lines)
        # cloud-init's NoCloud reads instance-id (with a hyphen); instance_id would be ignored.
        self.assertTrue(any(line.startswith("instance-id: ") for line in lines))

    def test_user_data_example_has_an_admin_and_no_real_secret(self) -> None:
        example = ic.uncomment_example((TEMPLATES / "user-data").read_text())
        self.assertTrue(example.startswith("#cloud-config\nhostname: arcade\n"))
        self.assertIn("users:\n  - name: admin\n", example)
        self.assertIn("REPLACE", example)
        self.assertNotRegex(example, r"\$[156]\$")

    def test_network_config_example_is_netplan_v2(self) -> None:
        example = ic.uncomment_example((TEMPLATES / "network-config").read_text())
        self.assertTrue(example.startswith("network:\n  version: 2\n"))

    def test_uncomment_refuses_an_uncommented_line_and_a_missing_block(self) -> None:
        with self.assertRaises(ic.CheckError):
            ic.uncomment_example("# BEGIN example\nkey: 1\n# END example\n")
        with self.assertRaises(ic.CheckError):
            ic.uncomment_example("# nothing\n")

    def test_profile_example_follows_the_schema(self) -> None:
        # A light check against the schema's own rules: keys, the release tag, systems and the mount.
        schema = json.loads((REPO / "schema/profile.schema.json").read_text())
        profile = json.loads((TEMPLATES / "profile.json.example").read_text())
        self.assertLessEqual(set(profile), set(schema["properties"]))
        self.assertLessEqual(set(schema["required"]), set(profile))
        self.assertRegex(profile["release"], schema["properties"]["release"]["pattern"])
        systems = set(schema["$defs"]["system"]["enum"])
        self.assertLessEqual(set(profile["systems"]), systems)
        source = schema["$defs"]["mount"]["properties"]["source"]["pattern"]
        self.assertRegex(profile["mounts"]["roms"]["source"], source)

    def test_config_txt_include_must_apply_to_every_board(self) -> None:
        self.assertTrue(ic.config_txt_includes("include arcade.txt\n", "arcade.txt"))
        self.assertTrue(ic.config_txt_includes("[pi5]\nx=1\n[all]\ninclude arcade.txt\n", "arcade.txt"))
        self.assertFalse(ic.config_txt_includes("[pi5]\ninclude arcade.txt\n", "arcade.txt"))
        self.assertFalse(ic.config_txt_includes("#include arcade.txt\n", "arcade.txt"))

    def test_config_txt_fragment_includes_arcade_txt(self) -> None:
        fragment = IMAGE / "layer/arcade-base.d/for/rpi-boot-firmware/config.txt.d/90-arcade"
        self.assertTrue(ic.config_txt_includes(fragment.read_text(), "arcade.txt"))


class ImageCheckTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.boot = Path(self.tmp.name) / "boot"
        self.root = Path(self.tmp.name) / "root"
        make_boot(self.boot)
        make_root(self.root)

    def problems(self, sfdisk: dict | None = None) -> list[str]:
        return ic.check_image(self.boot, self.root, sfdisk or SFDISK, KEY, ic.parse_version(RELEASE))

    def assertProblem(self, fragment: str, sfdisk: dict | None = None) -> None:
        problems = self.problems(sfdisk)
        self.assertTrue(any(fragment in p for p in problems), f"{fragment!r} not in {problems}")

    def test_good_image_passes(self) -> None:
        self.assertEqual(self.problems(), [])

    def test_partition_table(self) -> None:
        gpt = json.loads(json.dumps(SFDISK))
        gpt["partitiontable"]["label"] = "gpt"
        self.assertProblem("MBR", gpt)
        one = json.loads(json.dumps(SFDISK))
        one["partitiontable"]["partitions"].pop()
        self.assertProblem("1 partitions", one)
        unbootable = json.loads(json.dumps(SFDISK))
        del unbootable["partitiontable"]["partitions"][0]["bootable"]
        self.assertProblem("not marked bootable", unbootable)

    def test_partition_extents_are_bytes(self) -> None:
        self.assertEqual(ic.partition_extents(SFDISK), [(16384 * 512, 1048576 * 512), (1064960 * 512, 4194304 * 512)])

    def test_boot_files(self) -> None:
        (self.boot / "kernel_2712.img").unlink()
        write(self.boot, "arcade.txt", "dtoverlay=x\n")
        write(self.boot, "config.txt", "[pi5]\ninclude arcade.txt\n")
        write(self.boot, "arcade.conf", "profile=http://192.0.2.1/p.json\n")
        write(self.boot, "user-data", "#cloud-config\nusers: []\n")
        write(self.boot, "profile.json", "{}")
        for fragment in ("kernel_2712.img", "arcade.txt is not empty", "every board", "arcade.conf", "user-data sets", "profile.json"):
            with self.subTest(fragment=fragment):
                self.assertProblem(fragment)

    def test_agent_version_must_be_the_release(self) -> None:
        status = self.root / "var/lib/dpkg/status"
        status.write_text(status.read_text().replace(DEBIAN, "0.0.9"))
        self.assertProblem("arcade-agent is 0.0.9, expected 0.1.0~pr12.34")

    def test_missing_package(self) -> None:
        status = self.root / "var/lib/dpkg/status"
        status.write_text(status.read_text().replace("Package: nfs-common\nStatus: install ok installed", "Package: nfs-common\nStatus: deinstall ok config-files"))
        self.assertProblem("nfs-common is not installed")

    def test_cloud_init_seed(self) -> None:
        write(self.root, "etc/cloud/cloud.cfg.d/99_raspberry-pi.cfg", "datasource_list: [ NoCloud, None ]\n")
        self.assertProblem("file:///boot/firmware")
        write(self.root, "etc/cloud/cloud-init.disabled")
        self.assertProblem("cloud-init is disabled")

    def test_cmdline_finds_this_images_root(self) -> None:
        write(self.boot, "cmdline.txt", "console=tty1 root=PARTUUID=deadbeef-02 rootwait\n")
        self.assertProblem("expected exactly PARTUUID=abcd1234-02")
        write(self.boot, "cmdline.txt", "console=tty1 root=PARTUUID=abcd1234-02\n")
        self.assertProblem("no rootwait")
        write(self.boot, "cmdline.txt", "root=PARTUUID=abcd1234-02 rootwait init=/bin/sh\n")
        self.assertProblem("sets init=")
        self.assertEqual(ic.disk_id({"partitiontable": {"id": "0x1a2b"}}), "00001a2b")

    def test_kernel_modules_are_indexed(self) -> None:
        write(self.root, "usr/lib/modules/6.18.65+rpt-rpi-2712/modules.dep", "")
        self.assertProblem("modules.dep is missing or empty")
        status = self.root / "var/lib/dpkg/status"
        status.write_text(status.read_text().replace("linux-image-6.18.65+rpt-rpi-2712", "linux-headers-x"))
        self.assertProblem("no linux-image-<version>-rpi-2712 kernel package")

    def test_a_later_cloud_cfg_cannot_set_the_distro(self) -> None:
        # cloud-init merges cloud.cfg.d in name order, a later file winning (docs/image.md#first-boot).
        write(self.root, "etc/cloud/cloud.cfg.d/99_zzz-later.cfg", "system_info:\n  distro: raspberry-pi-os\n")
        self.assertProblem("sets cloud-init's distro after 99_zz-arcade.cfg")
        write(self.root, "etc/cloud/cloud.cfg.d/99_zzz-later.cfg", "system_info:\n  default_user:\n    name: pi\n")
        self.assertEqual(self.problems(), [])
        self.assertGreater("99_zz-arcade.cfg", "99_raspberry-pi.cfg")

    def test_cloud_distro_reads_the_top_level_mapping(self) -> None:
        self.assertEqual(ic.cloud_distro("# c\nsystem_info:\n  default_user: {}\n  distro: 'debian'  # x\n"), "debian")
        self.assertEqual(ic.cloud_distro("other:\n  distro: debian\nsystem_info:\n  x: 1\n"), None)
        self.assertEqual(ic.cloud_distro("system_info: {distro: rhel}\n"), "rhel")

    def test_cloud_init_distro(self) -> None:
        write(self.root, ic.ARCADE_CLOUD_CFG, "system_info:\n  distro: raspberry-pi-os\n")
        self.assertProblem("does not set cloud-init's distro to debian")
        (self.root / ic.ARCADE_CLOUD_CFG).unlink()
        self.assertProblem("does not set cloud-init's distro to debian")

    def test_password_set(self) -> None:
        write(self.root, "etc/shadow", "root:*:1::::::\narcade:$6$salt$hash:1::::::\nfree::1::::::\n")
        self.assertProblem("account arcade has a password set")
        self.assertProblem("account free has a password set")

    def test_baked_login_account(self) -> None:
        with (self.root / "etc/passwd").open("a") as f:
            f.write("pi:x:1001:1001::/home/pi:/bin/bash\n")
        self.assertProblem("login account pi")

    def test_frontend_user_has_no_sudo_and_no_keys(self) -> None:
        write(self.root, "etc/group", "sudo:x:27:arcade\n")
        write(self.root, "etc/sudoers.d/010_rpi-passwd", "arcade ALL=(ALL:ALL) ALL\n")
        write(self.root, "home/arcade/.ssh/authorized_keys", "ssh-ed25519 AAAA test\n")
        for fragment in ("in the sudo group", "grants arcade sudo", "holds keys"):
            with self.subTest(fragment=fragment):
                self.assertProblem(fragment)

    def test_no_frontend_user(self) -> None:
        write(self.root, "etc/passwd", "root:x:0:0:root:/root:/bin/bash\n")
        self.assertProblem("there is no arcade user")

    def test_host_keys_and_units(self) -> None:
        write(self.root, "etc/ssh/ssh_host_ed25519_key", "x")
        (self.root / "etc/systemd/system/multi-user.target.wants/arcade-growfs.service").unlink()
        self.assertProblem("host keys")
        self.assertProblem("arcade-growfs.service is not enabled")

    def test_profile_example_names_the_images_release(self) -> None:
        write(self.boot, "profile.json.example", (TEMPLATES / "profile.json.example").read_text())
        self.assertProblem(f"expected this image's '{RELEASE}'")

    def test_layer_writes_the_images_release_into_the_example(self) -> None:
        layer = (REPO / "image/layer/arcade-base.yaml").read_text()
        self.assertIn("profile.json.example", layer)
        self.assertIn('v${IGconf_artefact_version}', layer)

    def test_agent_boot_timer_enabled(self) -> None:
        (self.root / "etc/systemd/system/timers.target.wants/arcade-agent-boot.timer").unlink()
        self.assertProblem("arcade-agent-boot.timer is not enabled")

    def test_keyring_and_sources(self) -> None:
        write(self.root, ic.KEYRING_PATH, KEY + b"x")
        write(self.root, "etc/apt/sources.list.d/arcade.sources", "URIs: https://github.com/mcurcio/arcade/releases/download/v1.0.0/\n")
        self.assertProblem("not this run's apt-pubkey")
        self.assertProblem("names arcade's repository")

    def test_hostname(self) -> None:
        write(self.root, "etc/hostname", "pi5-abcdef\n")
        self.assertProblem("hostname is 'pi5-abcdef'")

    def test_cli_check_reports_and_fails(self) -> None:
        keyring = write(Path(self.tmp.name), "k.gpg", KEY)
        sfdisk = write(Path(self.tmp.name), "s.json", json.dumps(SFDISK))
        argv = ["check", "--boot", str(self.boot), "--root", str(self.root), "--sfdisk-json", str(sfdisk), "--keyring", str(keyring), "--release", RELEASE]
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(ic.main(argv), 0)
            (self.boot / "arcade.conf").unlink()
            self.assertEqual(ic.main(argv), 1)
        self.assertIn("FAIL: boot partition has no arcade.conf", out.getvalue())


STABLE_ASC = REPO / "release/keys/arcade-archive-keyring.asc"


class TrustTest(unittest.TestCase):
    """--expect-fingerprint: a release image trusts exactly the committed stable key."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.stable = ic.dearmor(STABLE_ASC.read_text())
        self.fpr = ic.fingerprints(self.stable)[0]

    def test_fingerprint_is_gpgs(self) -> None:
        # gpg --show-keys on the committed file prints the same 40 digits.
        shown = subprocess.run(["gpg", "--batch", "--with-colons", "--show-keys", str(STABLE_ASC)],
                               capture_output=True, text=True, check=True).stdout
        self.assertEqual([line.split(":")[9] for line in shown.splitlines() if line.startswith("fpr:")], [self.fpr])

    def test_exactly_the_expected_key_passes(self) -> None:
        write(self.root, ic.KEYRING_PATH, self.stable)
        self.assertEqual(ic.check_trust(self.root, self.stable, self.fpr.lower()), [])

    def test_another_key_or_a_second_key_fails(self) -> None:
        self.assertTrue(ic.check_trust(self.root, self.stable, "0" * 40))
        doubled = ic.check_trust(self.root, self.stable + self.stable, self.fpr)
        self.assertTrue(any("expected exactly" in p for p in doubled), doubled)
        self.assertTrue(ic.check_trust(self.root, b"not a key", self.fpr))

    def test_another_arcade_keyring_fails(self) -> None:
        write(self.root, "etc/apt/trusted.gpg.d/arcade-preview.gpg", self.stable)
        problems = ic.check_trust(self.root, self.stable, self.fpr)
        self.assertTrue(any("another arcade keyring" in p for p in problems), problems)

    def test_cli_fingerprints(self) -> None:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(ic.main(["fingerprints", str(STABLE_ASC)]), 0)
        self.assertEqual(out.getvalue(), self.fpr + "\n")


class ShippedFilesTest(unittest.TestCase):
    def test_growfs_unit_and_script_agree_on_the_stamp(self) -> None:
        unit = (IMAGE / "files/arcade-growfs.service").read_text()
        script = (IMAGE / "files/arcade-growfs.sh").read_text()
        stamp = re.search(r"ConditionPathExists=!(\S+)", unit).group(1)
        self.assertIn(f"stamp={stamp} ", script)

    def test_config_names_the_frontend_user_and_hostname(self) -> None:
        config = (IMAGE / "config/arcade-base.yaml").read_text()
        self.assertIn(f"user1: {ic.FRONTEND_USER}\n", config)
        self.assertIn(f"hostname: {ic.HOSTNAME}\n", config)

    def test_layers_install_what_the_check_requires(self) -> None:
        text = (IMAGE / "layer/arcade-os.yaml").read_text()
        listed = set(re.findall(r"^    - (\S+)$", text, re.M))
        # The rest come from rpi-image-gen's own layers (docs/image.md#what-is-in-the-image).
        from_upstream = {"openssh-server", "network-manager", "linux-image-rpi-2712", "raspi-firmware"}
        self.assertEqual(set(ic.REQUIRED_PACKAGES) - listed, from_upstream)


if __name__ == "__main__":
    unittest.main()
