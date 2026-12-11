#!/bin/bash
# The base image's smoke check (docs/image.md#what-the-smoke-check-proves): copies the boot
# partition out with mtools, mounts the root partition read-only, runs imagecheck.py's checks on
# them, then validates the boot templates' examples with the image's own cloud-init and netplan in a
# chroot. Needs root, mtools, and an arm64 host for the chroot.
#
#   sudo image/inspect.sh <image.img> <keyring.gpg> <release tag> [<fingerprint>]
#
# With a fingerprint (a release: the committed stable key's) it also checks that the image trusts
# exactly that key and no other arcade keyring.
set -euo pipefail

if [ $# -ne 3 ] && [ $# -ne 4 ]; then
	echo "usage: inspect.sh <image.img> <keyring.gpg> <release tag> [<fingerprint>]" >&2
	exit 2
fi
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
img=$1 keyring=$2 release=$3
expect=()
if [ $# -eq 4 ]; then
	expect=(--expect-fingerprint "$4")
fi

work=$(mktemp -d)
loops=()
cleanup() {
	set +e
	for m in root/tmp root/run root/proc root/dev root/boot/firmware root; do
		if mountpoint -q "$work/$m"; then
			umount "$work/$m"
		fi
	done
	for l in "${loops[@]}"; do
		losetup -d "$l"
	done
	rm -rf "$work"
}
trap cleanup EXIT

# mtools would otherwise refuse a FAT whose geometry does not match a floppy's.
export MTOOLS_SKIP_CHECK=1
sfdisk --json "$img" >"$work/sfdisk.json"
mapfile -t extents < <(python3 -I "$here/imagecheck.py" partitions "$work/sfdisk.json")
if [ "${#extents[@]}" -lt 2 ]; then
	echo "inspect.sh: $img has fewer than two partitions" >&2
	exit 1
fi
mkdir -p "$work/boot" "$work/root"
# The FAT boot partition is read with mtools, so no vfat driver is needed and nothing is written.
mcopy -s -p -n -i "$img@@${extents[0]% *}" ::/ "$work/boot/"
# The root partition through a read-only loop device at its offset (no partition scan, no udev);
# noload: no journal replay, so the check never writes to the image.
loops+=("$(losetup --find --show --read-only --offset "${extents[1]% *}" --sizelimit "${extents[1]#* }" "$img")")
mount -o ro,noload "${loops[0]}" "$work/root"

echo "== config.txt"
cat "$work/boot/config.txt"
echo "== cmdline.txt"
cat "$work/boot/cmdline.txt"
echo "== checks"
python3 -I "$here/imagecheck.py" check \
	--boot "$work/boot" --root "$work/root" --sfdisk-json "$work/sfdisk.json" \
	--keyring "$keyring" --release "$release" "${expect[@]}"

# The examples the boot templates carry must be valid for the cloud-init and netplan the image runs.
r="$work/root"
mount --bind "$work/boot" "$r/boot/firmware"
mount --bind /dev "$r/dev"
mount -t proc proc "$r/proc"
mount -t tmpfs tmpfs "$r/run"
mount -t tmpfs tmpfs "$r/tmp"

echo "== user-data example, cloud-init schema"
python3 -I "$here/imagecheck.py" uncomment "$work/boot/user-data" >"$r/tmp/user-data"
chroot "$r" cloud-init schema --config-file /tmp/user-data

echo "== network-config example, netplan generate (NetworkManager renderer)"
np="$r/tmp/netplan"
mkdir -p "$np/etc/netplan"
install -m 0600 "$r/usr/lib/netplan/00-network-manager-all.yaml" "$np/etc/netplan/"
python3 -I "$here/imagecheck.py" uncomment "$work/boot/network-config" >"$np/etc/netplan/50-cloud-init.yaml"
chmod 0600 "$np/etc/netplan/50-cloud-init.yaml"
# netplan asks systemd to reload, which cannot work in a chroot; its exit code is still its parse's.
chroot "$r" netplan generate --root-dir /tmp/netplan
connections=$(find "$np/run/NetworkManager/system-connections" -name '*.nmconnection' | wc -l)
if [ "$connections" -lt 2 ]; then
	echo "inspect.sh: netplan rendered $connections NetworkManager connections, expected eth0 and the Wi-Fi network" >&2
	exit 1
fi
echo "OK: inspect.sh passed for $img"
