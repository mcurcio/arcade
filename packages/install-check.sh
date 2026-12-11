#!/bin/sh
# Install the platform's built packages in a Debian trixie system (a container) and check what
# can be checked without a Raspberry Pi (docs/platform.md#ci): the dependencies resolve from
# Debian, the driver's libraries load, the frontend user and its tree exist, arcade.txt is written
# and emptied again on removal, the kernel pin parses, the units pass systemd-analyze verify, and
# the frontend's prepare step seeds the user's settings.
#
#   packages/install-check.sh DEBDIR        # as root, in a throwaway debian:trixie container
#
# arcade (the metapackage) is not installed: its other dependencies come from other parts. The
# release's install check installs every part together (docs/release.md#the-install-check).
set -eu

debs=${1:?usage: install-check.sh DEBDIR}
export DEBIAN_FRONTEND=noninteractive

mkdir -p /boot/firmware
: >/boot/firmware/arcade.txt # as the base image ships it
apt-get update -q
apt-get install -y -q --no-install-recommends systemd udev "$debs"/arcade-defaults_*.deb \
	"$debs"/arcade-controlblock_*.deb

fail() {
	echo "install-check: $*" >&2
	exit 1
}

getent passwd arcade >/dev/null || fail "no user arcade"
for dir in roms BIOS saves media; do
	[ "$(stat -c %U "/home/arcade/RetroPie/$dir")" = arcade ] || fail "/home/arcade/RetroPie/$dir"
done
grep -qx 'dtparam=spi=on' /boot/firmware/arcade.txt || fail "arcade.txt lacks dtparam=spi=on"
grep -qx arcade-controlblock /run/reboot-required.pkgs || fail "no reboot asked for"
if ldd /usr/bin/controlblock | grep 'not found'; then
	fail "controlblock's libraries do not resolve"
fi
for unit in arcade-frontend arcade-controlblock; do
	[ -L "/etc/systemd/system/multi-user.target.wants/$unit.service" ] || fail "$unit not enabled"
done
# The frontend refers to units and a command of other parts (arcade-emulationstation, arcade-agent),
# which are absent here; every other finding fails.
verify=$(systemd-analyze verify /usr/lib/systemd/system/arcade-frontend.service \
	/usr/lib/systemd/system/arcade-controlblock.service 2>&1 |
	grep -v -e '/usr/bin/emulationstation' -e 'arcade-dpkg-repair.service' -e 'arcade-setup-message.service' || true)
[ -z "$verify" ] || fail "systemd-analyze verify: $verify"
apt-cache policy linux-image-rpi-2712 >/dev/null || fail "apt cannot read the kernel pin"
su -s /bin/sh arcade -c 'HOME=/home/arcade /usr/lib/arcade-defaults/arcade-frontend-prepare'
[ -s /home/arcade/.emulationstation/es_input.cfg ] || fail "es_input.cfg not seeded"
[ -s "/home/arcade/.config/retroarch/autoconfig/ControlBlock Arcade Gamepad.cfg" ] || fail "autoconfig not written"

apt-get remove -y -q arcade-controlblock
[ ! -s /boot/firmware/arcade.txt ] || fail "arcade.txt not emptied on removal"
echo "install-check: ok"
