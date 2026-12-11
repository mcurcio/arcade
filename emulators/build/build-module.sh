#!/bin/bash
# Build one emulator package: run RetroPie-Setup's scripts for a module, capture what its install and
# configure did, and package that (docs/emulators.md#how-a-module-is-built). Run as root inside the
# container emulators/build/container.sh prepared, from the repository root:
#
#   emulators/build/build-module.sh <module> <out-dir>            # build; .debs land in <out-dir>
#   emulators/build/build-module.sh --dry-run <module> <out-dir>  # print the actions, run nothing
#
# <module> is a `module` of emulators/modules.json. WORK (default /tmp/arcade-emulators) holds the
# RetroPie-Setup checkout, the snapshots, the stage and the debian build tree.
set -euo pipefail

dry_run=0
if [[ "${1:-}" == "--dry-run" ]]; then
	dry_run=1
	shift
fi
if [[ $# -ne 2 ]]; then
	echo "usage: $0 [--dry-run] <module> <out-dir>" >&2
	exit 2
fi
module_arg=$1
out=$2

repo="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
tools="$repo/emulators/tools"
work="${WORK:-/tmp/arcade-emulators}"
retropie="$work/RetroPie-Setup"
stage="$work/stage/$module_arg"

# MODULE KIND PACKAGE VERSION OPTIONAL DEPENDS OWNED RETROPIE_URL RETROPIE_COMMIT RETROPIE_PLATFORM
env_lines="$(python3 -I "$tools/pins.py" env "$module_arg")"
eval "$env_lines"

# What RetroPie-Setup writes, besides its build trees: the install trees and configs under
# /opt/retropie, the frontend user's home, EmulationStation's system list and themes, the input
# udev rule, the launcher (docs/emulators.md#what-a-package-holds).
roots=(/opt/retropie /etc/emulationstation /etc/udev/rules.d /home/arcade /usr/bin/emulationstation /usr/local/share)

# RetroPie-Setup detects the platform from the running board; the build runs on an arm64 runner, so
# it is told: a Raspberry Pi 5 (cortex-a76, GLES 3.1) with the KMS/DRM graphics stack (a container
# would otherwise count as a board without vc4 and choose the legacy videocore stack), building every
# module from source (it publishes no trixie binaries) for the frontend user.
export __platform="$RETROPIE_PLATFORM" __has_kms=1 __has_binaries=0 __user=arcade __nodialog=1

run() {
	printf '+ %s\n' "$*"
	[[ "$dry_run" -eq 1 ]] || "$@"
}

# retropie_packages.sh exits non-zero when an action reports an error (rp_callModule's md_ret_errors).
rp() {
	run "$retropie/retropie_packages.sh" "$@"
}

snapshot() {
	run python3 -I "$tools/capture.py" snapshot "$work/$1.json" "${roots[@]}"
}

field() {
	# A scriptmodule's rp_module_<name> value, for the package's description and copyright.
	sed -n "s/^rp_module_$1=\"\(.*\)\"$/\1/p" "$2" | head -n 1
}

echo "== $PACKAGE $VERSION (RetroPie-Setup $RETROPIE_COMMIT, module $MODULE, platform $__platform)"
run rm -rf "$retropie" "$stage" "$work/build"
run mkdir -p "$work" "$out"
run git init --quiet "$retropie"
run git -C "$retropie" fetch --quiet --depth 1 "$RETROPIE_URL" "$RETROPIE_COMMIT"
run git -C "$retropie" checkout --quiet FETCH_HEAD
run python3 -I "$tools/pins.py" apply "$retropie"
package_args=(--stage "$stage" --work "$work/build" --out "$out" --package "$PACKAGE" --version "$VERSION"
	--module "$MODULE")

if [[ "$KIND" == "common" ]]; then
	# RetroPie-Setup's setupDirectories runs before any action: the shared folders, the user's
	# RetroPie tree and /opt/retropie/lib. Capture it around an action that changes nothing else.
	snapshot before
	rp runcommand help
	snapshot after
	run python3 -I "$tools/capture.py" diff "$work/before.json" "$work/after.json" "$stage" \
		--package "$PACKAGE" --module "$MODULE"
	run python3 -I "$tools/package.py" "${package_args[@]}" --template "$repo/emulators/common/debian" \
		--arch all --depends "python3${DEPENDS:+, $DEPENDS}" \
		--summary "RetroPie-Setup's shared layout and the emulator packages' configuration tool" \
		--long "RetroPie-Setup's shared folders and shell libraries, and arcade-retropie-config, which puts the configuration of the installed arcade emulator packages in place whenever one is installed or removed." \
		--source "$RETROPIE_URL" --commit "$RETROPIE_COMMIT" \
		--extra "$repo/emulators/common/arcade_retropie_config.py"
	exit 0
fi

# Distribution SDL2 rather than RetroPie's own build of it (docs/emulators.md#sdl2): dpkg-shlibdeps
# then names Raspberry Pi OS's libsdl2 package, which apt can install on the cabinet.
run mkdir -p /opt/retropie/configs/all
if [[ "$dry_run" -eq 1 ]]; then
	echo "+ echo 'own_sdl2 = \"0\"' >> /opt/retropie/configs/all/retropie.cfg"
else
	grep -q '^own_sdl2' /opt/retropie/configs/all/retropie.cfg 2>/dev/null ||
		echo 'own_sdl2 = "0"' >>/opt/retropie/configs/all/retropie.cfg
fi

# depends also runs setupDirectories, so the shared folders exist before the first snapshot and stay
# out of this module's package (arcade-retropie-common carries them).
rp "$MODULE" depends
rp "$MODULE" sources
rp "$MODULE" build
snapshot before
rp "$MODULE" install
rp "$MODULE" configure
snapshot after
owned_args=()
for prefix in $OWNED; do
	owned_args+=(--owned "$prefix")
done
run python3 -I "$tools/capture.py" diff "$work/before.json" "$work/after.json" "$stage" \
	--package "$PACKAGE" --module "$MODULE" "${owned_args[@]}"

script="$(find "$retropie/scriptmodules" -name "$MODULE.sh" -print -quit 2>/dev/null || true)"
desc="$MODULE"
licence=""
source_url="$RETROPIE_URL"
source_commit="$RETROPIE_COMMIT"
if [[ -n "$script" && "$dry_run" -eq 0 ]]; then
	desc="$(field desc "$script")"
	licence="$(field licence "$script")"
	repo_line="$(field repo "$script")"
	if [[ -n "$repo_line" ]]; then
		read -r _ source_url _ source_commit <<<"$repo_line"
	fi
fi
run python3 -I "$tools/package.py" "${package_args[@]}" --template "$repo/emulators/debian" --arch any \
	--depends "$DEPENDS" --summary "$MODULE for the arcade cabinet (RetroPie-Setup module)" --long "$desc" \
	--licence "${licence:-see the upstream source}" --source "$source_url" --commit "$source_commit"
