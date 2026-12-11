#!/bin/bash
# Puts a run's repository key into a built image (docs/image.md#ci): a preview's base image is
# cached without its run's key, since a preview's key is made by the job that signs, so each run
# writes its own key into the root partition's /usr/share/keyrings/arcade-archive-keyring.gpg,
# where the image's arcade-base layer puts it. Needs root.
#
#   sudo image/trust-keyring.sh <image.img> <keyring.gpg>
set -euo pipefail

if [ $# -ne 2 ]; then
	echo "usage: trust-keyring.sh <image.img> <keyring.gpg>" >&2
	exit 2
fi
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
img=$1 keyring=$2
[ -f "$keyring" ] || { echo "trust-keyring.sh: no file $keyring" >&2; exit 2; }

work=$(mktemp -d)
loop=""
cleanup() {
	set +e
	if mountpoint -q "$work/root"; then umount "$work/root"; fi
	if [ -n "$loop" ]; then losetup -d "$loop"; fi
	rm -rf "$work"
}
trap cleanup EXIT

sfdisk --json "$img" >"$work/sfdisk.json"
mapfile -t extents < <(python3 -I "$here/imagecheck.py" partitions "$work/sfdisk.json")
if [ "${#extents[@]}" -lt 2 ]; then
	echo "trust-keyring.sh: $img has fewer than two partitions" >&2
	exit 1
fi
mkdir -p "$work/root"
# The root partition through a loop device at its offset, as inspect.sh reads it (no partition scan).
loop=$(losetup --find --show --offset "${extents[1]% *}" --sizelimit "${extents[1]#* }" "$img")
mount "$loop" "$work/root"
target="$work/root/usr/share/keyrings/arcade-archive-keyring.gpg"
[ -f "$target" ] || { echo "trust-keyring.sh: the image has no /usr/share/keyrings/arcade-archive-keyring.gpg" >&2; exit 1; }
install -m 0644 -o root -g root "$keyring" "$target"
sync
echo "trust-keyring.sh: $img now trusts $(python3 -I "$here/imagecheck.py" fingerprints "$keyring" | tr '\n' ' ')"
