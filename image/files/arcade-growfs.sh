#!/bin/sh
# Grows the root partition to the end of the card and the ext4 filesystem into it, online, once.
# The image ships a root just big enough for L0; the cores and the frontend arcade-agent installs
# need the rest of the card (docs/image.md#first-boot). Raspberry Pi OS does this in its own
# initramfs, which this image does not carry; growpart is cloud-guest-utils'.
#
# Installed as /usr/local/sbin/arcade-growfs and run by arcade-growfs.service. A failure leaves no
# stamp, so the next boot tries again.
set -eu

stamp=/var/lib/arcade-growfs/done # arcade-growfs.service checks the same path

root_src=$(findmnt -no SOURCE /)
root_dev=$(readlink -f "$root_src")
case "$root_dev" in
	/dev/*) ;;
	*)
		echo "arcade-growfs: root is on $root_src, not a block device; nothing to grow" >&2
		exit 0
		;;
esac

name=${root_dev##*/}
disk=$(lsblk -no PKNAME "$root_dev" | head -n1)
part=$(cat "/sys/class/block/$name/partition")
case "$part" in
	'' | *[!0-9]*)
		echo "arcade-growfs: cannot tell the partition number of $root_dev" >&2
		exit 1
		;;
esac
if [ -z "$disk" ]; then
	echo "arcade-growfs: cannot tell which disk holds $root_dev" >&2
	exit 1
fi

# growpart exits 0 when it grew the partition, 1 when it was already full size, 2 on an error.
rc=0
growpart "/dev/$disk" "$part" || rc=$?
case "$rc" in
	0 | 1) ;;
	*)
		echo "arcade-growfs: growpart /dev/$disk $part failed (exit $rc)" >&2
		exit 1
		;;
esac
resize2fs "$root_dev"

mkdir -p "${stamp%/*}"
: >"$stamp"
echo "arcade-growfs: /dev/$disk partition $part fills the card"
