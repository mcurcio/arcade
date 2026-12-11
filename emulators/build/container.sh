#!/bin/bash
# Turn a debian:trixie container into the build system the emulator packages are built on: Raspberry
# Pi OS (trixie) userland, the tools build-module.sh needs, and the frontend user `arcade`
# (docs/emulators.md#the-build-container). Run as root inside the container, from the repository root:
#
#   emulators/build/container.sh            # set up
#   emulators/build/container.sh --dry-run  # print what it would do
#
# The packages link against what Raspberry Pi OS ships (its Mesa, FFmpeg, SDL), so the container gets
# archive.raspberrypi.com's trixie repository, trusted through the key committed beside this script
# (fingerprint CF8A 1AF5 02A2 AA2D 763B AE7E 82B1 2992 7FA3 303E, checked below), then a full upgrade
# so Raspberry Pi's builds replace Debian's where it has its own. The key is the copy in
# raspberrypi-archive-keyring 2025.1+rpt1 (/etc/apt/trusted.gpg.d/raspberrypi-archive.asc): the older
# raspberrypi.gpg.key download binds the same key with SHA-1 signatures, which trixie's apt (sqv)
# rejects since 2026-02-01.
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
key_fingerprint="CF8A1AF502A2AA2D763BAE7E82B129927FA3303E"
keyring=/usr/share/keyrings/raspberrypi-archive-keyring.asc
frontend_user=arcade

dry_run=0
[[ "${1:-}" == "--dry-run" ]] && dry_run=1

run() {
	if [[ "$dry_run" -eq 1 ]]; then
		printf '+ %s\n' "$*"
	else
		"$@"
	fi
}

export DEBIAN_FRONTEND=noninteractive

run apt-get update
run apt-get install -y --no-install-recommends ca-certificates gpg gpgv
if [[ "$dry_run" -eq 0 ]]; then
	actual="$(gpg --show-keys --with-colons "$here/raspberrypi-archive-keyring.asc" | awk -F: '/^fpr:/ {print $10; exit}')"
	if [[ "$actual" != "$key_fingerprint" ]]; then
		echo "container.sh: the committed Raspberry Pi archive key is $actual, expected $key_fingerprint" >&2
		exit 1
	fi
fi
run install -m 0644 "$here/raspberrypi-archive-keyring.asc" "$keyring"
if [[ "$dry_run" -eq 1 ]]; then
	echo "+ write /etc/apt/sources.list.d/raspi.sources (https://archive.raspberrypi.com/debian/ trixie main)"
else
	cat >/etc/apt/sources.list.d/raspi.sources <<EOF
Types: deb
URIs: https://archive.raspberrypi.com/debian/
Suites: trixie
Components: main
Signed-By: $keyring
EOF
fi
run apt-get update
run apt-get full-upgrade -y
# RetroPie-Setup installs each module's own build dependencies (its depends action); these are what
# it and the packaging need before that: git for its sources, iproute2 for its isConnected (it asks
# `ip route` for a route to the Internet before installing a module it depends on, as runcommand
# does kmsxx), debhelper and dpkg-dev for package.py.
run apt-get install -y --no-install-recommends \
	build-essential debhelper dpkg-dev fakeroot git iproute2 lsb-release python3 sudo xz-utils
if ! id "$frontend_user" >/dev/null 2>&1; then
	run useradd --create-home --shell /bin/bash "$frontend_user"
fi
