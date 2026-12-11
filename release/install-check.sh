#!/usr/bin/env bash
# Install a release the way a cabinet does and check the result (docs/release.md#the-install-check).
# Run as root in a throwaway debian:trixie container on arm64, with the repository checkout at /src:
#
#   release/install-check.sh <release URL> <keyring.gpg> <debian version> <profile.json>
#
# It is the one place every part's packages meet before a card does: Raspberry Pi OS's archive and
# the release's repository as the apt sources, arcade-agent first (the base image bakes it in), then
# the agent's own transaction, `arcade=<version>` and every arcade-lr-* core at its listed version
# with the agent's apt options. That proves dependency resolution across the parts, that no two
# packages ship the same file, and the maintainer-script and trigger order (arcade-defaults creates
# the user arcade, arcade-retropie-config's trigger then gives it the configuration). Then the
# installed agent validates and renders the profile against the installed defaults, writing nothing.
# It cannot run a converge (no systemd as PID 1, no mounts) nor show a screen: that is hardware's.
set -euo pipefail
[ "$#" -eq 4 ] || { echo "usage: $0 <release URL> <keyring> <version> <profile.json>" >&2; exit 2; }
base=$1 keyring=$2 version=$3 profile=$4
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
export DEBIAN_FRONTEND=noninteractive
failures=0
fail() { echo "FAIL: $*" >&2; failures=$((failures + 1)); }
pass() { echo "ok: $*"; }

# The cabinet's OS: Debian trixie plus Raspberry Pi's archive, whose libraries the emulator packages
# were linked against (the same key and source as the emulators' build container,
# docs/emulators.md#the-build-container), and the boot partition's empty arcade.txt.
apt-get update -q -o Acquire::Retries=5
apt-get install -y -q --no-install-recommends ca-certificates
install -m 0644 "$here/../emulators/build/raspberrypi-archive-keyring.asc" \
	/usr/share/keyrings/raspberrypi-archive-keyring.asc
cat >/etc/apt/sources.list.d/raspi.sources <<SOURCE
Types: deb
URIs: https://archive.raspberrypi.com/debian/
Suites: trixie
Components: main
Signed-By: /usr/share/keyrings/raspberrypi-archive-keyring.asc
SOURCE
# The line the agent writes (docs/agent.md#packages).
cat >/etc/apt/sources.list.d/arcade.sources <<SOURCE
Types: deb
URIs: $base
Suites: ./
Signed-By: $keyring
SOURCE
mkdir -p /boot/firmware
: >/boot/firmware/arcade.txt
apt-get update -q -o Acquire::Retries=5 -o APT::Update::Error-Mode=any

# The cores the release lists, at their listed versions: only the release's repository has them.
mapfile -t cores < <(apt-cache dumpavail |
	awk '/^Package: / { p = $2 } /^Version: / && p ~ /^arcade-lr-/ { print p "=" $2 }' | sort -u)
[ "${#cores[@]}" -gt 0 ] || { echo "install-check: the release lists no arcade-lr-* core" >&2; exit 1; }

opts=(-o Dpkg::Options::=--force-confdef -o Dpkg::Options::=--force-confold)
apt-get install -y -q --no-install-recommends "${opts[@]}" "arcade-agent=$version"
apt-get install -y -q --no-install-recommends "${opts[@]}" "arcade=$version" "${cores[@]}"
pass "apt installed arcade=$version and ${#cores[@]} cores in one transaction"

if [ -z "$(dpkg --audit)" ]; then
	pass "every package is configured"
else
	fail "dpkg --audit: $(dpkg --audit)"
fi
if getent passwd arcade >/dev/null; then pass "the user arcade exists"; else fail "no user arcade"; fi
for unit in multi-user.target.wants/arcade-frontend.service multi-user.target.wants/arcade-controlblock.service \
	timers.target.wants/arcade-agent.timer timers.target.wants/arcade-agent-boot.timer \
	multi-user.target.wants/arcade-dpkg-repair.service; do
	if [ -L "/etc/systemd/system/$unit" ]; then pass "${unit#*/} is enabled"; else fail "${unit#*/} is not enabled"; fi
done
if [ "$(stat -c %U /opt/retropie/configs/all 2>/dev/null)" = arcade ]; then
	pass "the RetroPie configuration is the arcade user's"
else
	fail "/opt/retropie/configs/all is not owned by arcade (trigger ran before the user existed?)"
fi
for system in arcade nes snes megadrive gb gba psx pcengine atari2600; do
	grep -q "<name>$system</name>" /etc/emulationstation/es_systems.cfg 2>/dev/null ||
		fail "es_systems.cfg does not list $system"
done
pass "es_systems.cfg checked"
main=/opt/retropie/configs/all/retroarch.cfg
first_key=$(grep -n -m1 -E '^[[:space:]]*[a-z_0-9]+[[:space:]]*=' "$main" | cut -d: -f1 || true)
include=$(grep -n -m1 -F '#include "/usr/share/arcade/retroarch/retroarch.cfg"' "$main" | cut -d: -f1 || true)
if [ -n "$include" ] && { [ -z "$first_key" ] || [ "$include" -lt "$first_key" ]; }; then
	pass "RetroArch's main config includes arcade's base settings first"
else
	fail "$main does not include /usr/share/arcade/retroarch/retroarch.cfg before its own keys"
fi

# No package of the release adds a key apt trusts: a cabinet trusts only the keyring its image baked
# and its source's Signed-By names (docs/release.md#signing).
mapfile -t trusted < <(dpkg-query -W -f='${Package}\n' 'arcade*' | xargs -r dpkg -L 2>/dev/null |
	grep -E '^(/usr/share/keyrings|/etc/apt/trusted\.gpg\.d|/etc/apt/keyrings)/.' || true)
if [ "${#trusted[@]}" -eq 0 ]; then
	pass "no arcade package ships a keyring"
else
	fail "arcade packages ship keyrings: ${trusted[*]}"
fi

# Every arcade unit, now that every part is installed. systemd-analyze verify needs no running systemd.
mapfile -t units < <(find /usr/lib/systemd/system -maxdepth 1 -name 'arcade*' \( -name '*.service' -o -name '*.timer' \) | sort)
if out=$(systemd-analyze verify "${units[@]}" 2>&1) && [ -z "$out" ]; then
	pass "systemd-analyze verify: ${#units[@]} units"
else
	fail "systemd-analyze verify: $out"
fi

# The installed agent against the installed defaults: the release's schema and a dry render.
if arcade-agent check-profile "$profile" --schema /usr/share/arcade/profile.schema.json; then
	pass "the profile validates against the installed schema"
else
	fail "the profile does not validate against the installed schema"
fi
if arcade-agent render --dry-run --profile "file://$profile" >/tmp/render.out; then
	pass "arcade-agent render --dry-run: $(grep -c '^=== ' /tmp/render.out) files"
else
	fail "arcade-agent render --dry-run failed"
fi

if [ "$failures" -gt 0 ]; then
	echo "install-check: $failures check(s) failed" >&2
	exit 1
fi
echo "install-check: ok"
