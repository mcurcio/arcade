#!/bin/bash
# Builds arcade's base image with rpi-image-gen at the commit pinned below (docs/image.md#building-it).
# arm64 Linux only: rpi-image-gen builds natively, so CI runs this on ubuntu-24.04-arm.
#
#   image/build.sh --release <tag> --agent-deb <file> --keyring <file> --out <dir> \
#                  [--work <dir>] [--install-deps]
#
# --release     the release tag, with or without its leading v (v0.1.0, 0.1.0-pr.c0123456789ab)
# --agent-deb   the arcade-agent .deb to install (from the debs-agent artifact)
# --keyring     the release repository's public key, dearmored (from the apt-pubkey artifact)
# --out         where the raw image lands, as arcade-base-<version>.img
# --work        rpi-image-gen's clone and work tree (default: ./work, which needs tens of GB)
# --install-deps  run rpi-image-gen's install_deps.sh with sudo first
set -euo pipefail

# raspberrypi/rpi-image-gen v2.10.0, by full commit. To bump it, read docs/image.md#changing-it.
RPI_IMAGE_GEN_REPO=https://github.com/raspberrypi/rpi-image-gen.git
RPI_IMAGE_GEN_COMMIT=465677024ad3396144819fdb81646cce882af14f

here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
release="" agent_deb="" keyring="" out="" work="$PWD/work" install_deps=0
while [ $# -gt 0 ]; do
	case "$1" in
	--release) release=$2; shift 2 ;;
	--agent-deb) agent_deb=$2; shift 2 ;;
	--keyring) keyring=$2; shift 2 ;;
	--out) out=$2; shift 2 ;;
	--work) work=$2; shift 2 ;;
	--install-deps) install_deps=1; shift ;;
	*) echo "build.sh: unknown argument $1" >&2; exit 2 ;;
	esac
done
for name in release agent_deb keyring out; do
	if [ -z "${!name}" ]; then
		echo "build.sh: --${name//_/-} is required" >&2
		exit 2
	fi
done
[ -f "$agent_deb" ] || { echo "build.sh: no file $agent_deb" >&2; exit 2; }
[ -f "$keyring" ] || { echo "build.sh: no file $keyring" >&2; exit 2; }

version=$(python3 -I "$here/imagecheck.py" version "$release" --field plain)
agent_deb=$(realpath "$agent_deb")
keyring=$(realpath "$keyring")
mkdir -p "$work" "$out"
work=$(realpath "$work")
out=$(realpath "$out")

tool="$work/rpi-image-gen"
if [ "$(git -C "$tool" rev-parse HEAD 2>/dev/null || true)" != "$RPI_IMAGE_GEN_COMMIT" ]; then
	rm -rf "$tool"
	git init -q "$tool"
	git -C "$tool" fetch -q --depth 1 "$RPI_IMAGE_GEN_REPO" "$RPI_IMAGE_GEN_COMMIT"
	git -C "$tool" checkout -q FETCH_HEAD
fi
echo "rpi-image-gen at $(git -C "$tool" rev-parse HEAD)"

if [ "$install_deps" = 1 ]; then
	(cd "$tool" && sudo ./install_deps.sh)
fi

(
	cd "$tool"
	./rpi-image-gen build -S "$here" -c arcade-base.yaml -- \
		"IGconf_sys_workroot=$work/build" \
		"IGconf_artefact_version=$version" \
		"IGconf_arcade_agent_deb=$agent_deb" \
		"IGconf_arcade_keyring=$keyring"
)

# image-base puts genimage's output in image-<name>-<version>/ under the work root; image-rpios
# names the disk image <name>.<suffix> (config/arcade-base.yaml: arcade-base, img).
raw="$work/build/image-arcade-base-$version/arcade-base.img"
if [ ! -f "$raw" ]; then
	echo "build.sh: rpi-image-gen made no $raw" >&2
	ls -la "$work/build" >&2 || true
	exit 1
fi
cp --sparse=always "$raw" "$out/arcade-base-$version.img"
echo "$out/arcade-base-$version.img"
