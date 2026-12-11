#!/bin/bash
# Install the emulator packages the way a cabinet does and check the result
# (docs/emulators.md#the-install-test). Run as root inside a fresh container that
# emulators/build/container.sh prepared (Raspberry Pi OS's repository, the `arcade` user), from the
# repository root:
#
#   emulators/build/install-test.sh <folder-of-debs>
#
# It proves what the build alone cannot: apt resolves every Depends dpkg-shlibdeps computed against
# Raspberry Pi OS's archive, every binary finds its libraries, arcade-retropie-config's trigger puts
# the configuration in place, and removing a core takes its configuration with it.
set -euo pipefail

if [[ $# -ne 1 ]]; then
	echo "usage: $0 <folder-of-debs>" >&2
	exit 2
fi
debs="$(cd "$1" && pwd)"
repo="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
failures=0

fail() {
	echo "FAIL: $*" >&2
	failures=$((failures + 1))
}

pass() {
	echo "ok: $*"
}

# Modules, packages and whether each is optional, from modules.json.
mapfile -t rows < <(python3 -I - "$repo/emulators/modules.json" <<'EOF'
import json, sys
for e in json.load(open(sys.argv[1]))["modules"]:
    print(e["module"], e["package"], "optional" if e.get("optional") else "required")
EOF
)

export DEBIAN_FRONTEND=noninteractive
apt-get install -y --no-install-recommends file
apt-get install -y "$debs"/*.deb

installed=()
for row in "${rows[@]}"; do
	read -r module package need <<<"$row"
	if dpkg-query -W -f '${Status}' "$package" 2>/dev/null | grep -q 'install ok installed'; then
		installed+=("$module")
		pass "$package is installed"
	elif [[ "$need" == optional ]]; then
		echo "note: optional $package was not built"
	else
		fail "$package is not installed"
	fi
done

# Every ELF file finds its libraries.
missing="$(find /opt/retropie -type f \( -perm -u+x -o -name '*.so' \) -print0 |
	xargs -0 -r file --no-pad | awk -F: '/ELF/ {print $1}' |
	while read -r elf; do ldd "$elf" 2>/dev/null | sed -n "s|^\s*\(\S*\) => not found|$elf: \1|p"; done)"
if [[ -n "$missing" ]]; then
	fail "libraries not found:"$'\n'"$missing"
else
	pass "every binary under /opt/retropie finds its libraries"
fi

if /opt/retropie/emulators/retroarch/bin/retroarch --version >/dev/null 2>&1; then
	pass "retroarch --version runs"
else
	fail "retroarch --version fails"
fi

# Each installed core is an emulator of its systems, and those systems are in EmulationStation's list.
for module in "${installed[@]}"; do
	[[ "$module" == lr-* ]] || continue
	if grep -qs "^$module = " /opt/retropie/configs/*/emulators.cfg; then
		pass "$module is in an emulators.cfg"
	else
		fail "$module is in no /opt/retropie/configs/*/emulators.cfg"
	fi
done
for system in arcade nes snes megadrive gb gba psx pcengine atari2600; do
	if grep -q "<name>$system</name>" /etc/emulationstation/es_systems.cfg; then
		pass "es_systems.cfg lists $system"
	else
		fail "es_systems.cfg does not list $system"
	fi
done
if grep -q "/home/arcade/RetroPie/roms/nes" /etc/emulationstation/es_systems.cfg; then
	pass "systems read ROMs from the arcade user's RetroPie tree"
else
	fail "es_systems.cfg does not point at /home/arcade/RetroPie/roms"
fi
if [[ "$(stat -c %U /opt/retropie/configs/all)" == arcade && -L /home/arcade/.emulationstation ]]; then
	pass "the configuration is the arcade user's and ~/.emulationstation links into it"
else
	fail "configuration ownership or the ~/.emulationstation link is wrong"
fi

# RetroArch's main config includes arcade-defaults' base settings before any key of its own, since
# RetroArch keeps the first value it reads (docs/platform.md#what-the-other-packages-read).
main=/opt/retropie/configs/all/retroarch.cfg
first_key="$(grep -n -m1 -E '^[[:space:]]*[a-z_0-9]+[[:space:]]*=' "$main" | cut -d: -f1)"
include_line="$(grep -n -m1 -F '#include "/usr/share/arcade/retroarch/retroarch.cfg"' "$main" | cut -d: -f1)"
if [[ -n "$include_line" && ( -z "$first_key" || "$include_line" -lt "$first_key" ) ]]; then
	pass "$main includes the arcade base settings before its own keys"
else
	fail "$main does not include /usr/share/arcade/retroarch/retroarch.cfg before its own keys"
fi

# Applying again changes nothing.
again="$(arcade-retropie-config apply)"
if [[ "$again" == *'"changed": []'* ]]; then
	pass "arcade-retropie-config apply is idempotent"
else
	fail "a second apply changed: $again"
fi

# Removing a core removes its emulator line, and a changed seed survives the removal.
echo "# the owner's change" >>/opt/retropie/configs/nes/retroarch.cfg
apt-get remove -y arcade-lr-fceumm
if grep -qs '^lr-fceumm = ' /opt/retropie/configs/nes/emulators.cfg; then
	fail "removing arcade-lr-fceumm left its emulators.cfg line"
else
	pass "removing arcade-lr-fceumm removed its emulators.cfg line"
fi
if grep -q "the owner's change" /opt/retropie/configs/nes/retroarch.cfg; then
	pass "a changed configuration file survives its package's removal"
else
	fail "a changed configuration file was removed or overwritten"
fi
apt-get install -y "$debs"/arcade-lr-fceumm_*.deb
if grep -qs '^lr-fceumm = ' /opt/retropie/configs/nes/emulators.cfg; then
	pass "reinstalling arcade-lr-fceumm restored its emulator line"
else
	fail "reinstalling arcade-lr-fceumm did not restore its emulator line"
fi

if [[ "$failures" -gt 0 ]]; then
	echo "$failures check(s) failed" >&2
	exit 1
fi
echo "all install checks passed"
