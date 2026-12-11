#!/usr/bin/env bash
# apt itself reads a published release (docs/release.md#verifying-a-release): run as root in a
# throwaway Debian trixie container, it makes the release the only apt source, with the flat-repository
# line a cabinet's agent writes (Suites ./, Signed-By the key), updates, and downloads every package
# the release lists at its listed version, so apt checks each signature, hash and URL itself.
#
#   release/apt-check.sh <release URL> <keyring.gpg> <debian version of arcade's own packages>
set -euo pipefail
[ "$#" -eq 3 ] || { echo "usage: $0 <release URL> <keyring> <version>" >&2; exit 2; }
base=$1 keyring=$2 version=$3

# The cabinet's OS has ca-certificates (image/layer/arcade-os.yaml); the debian:trixie image does not,
# and without it apt cannot verify an https:// server at all. Install it from Debian first, while
# Debian is still a source.
case "$base" in
https://*)
	if [ ! -s /etc/ssl/certs/ca-certificates.crt ]; then
		apt-get update -q -o Acquire::Retries=5
		DEBIAN_FRONTEND=noninteractive apt-get install -y -q --no-install-recommends ca-certificates
	fi
	;;
esac

rm -f /etc/apt/sources.list /etc/apt/sources.list.d/*
cat >/etc/apt/sources.list.d/arcade.sources <<SOURCE
Types: deb
URIs: $base
Suites: ./
Signed-By: $keyring
SOURCE
apt-get update -o Acquire::Retries=5 -o APT::Update::Error-Mode=any

# The release is the only source, so everything apt can install is the release's (dumpavail reads
# apt's own lists, however apt stored them).
mapfile -t wanted < <(apt-cache dumpavail | awk '/^Package: / { p = $2 } /^Version: / { print p "=" $2 }' | sort -u)
[ "${#wanted[@]}" -gt 0 ] || { echo "apt-check: the release lists no packages" >&2; exit 1; }
printf '%s\n' "${wanted[@]}" | grep -qxF "arcade-agent=$version" ||
	{ echo "apt-check: the release has no arcade-agent $version" >&2; exit 1; }

# The metapackage the agent installs names every other package of the release at an exact version
# (docs/platform.md#arcade): each of those must be in the release, or no cabinet can install it.
if printf '%s\n' "${wanted[@]}" | grep -qxF "arcade=$version"; then
	depends=$(apt-cache show "arcade=$version" | sed -n 's/^Depends: //p')
	missing=0
	while read -r dep; do
		if [[ $dep =~ ^(arcade-[a-z0-9.+-]+)\ \(=\ ([^\)]+)\)$ ]]; then
			printf '%s\n' "${wanted[@]}" | grep -qxF "${BASH_REMATCH[1]}=${BASH_REMATCH[2]}" ||
				{ echo "apt-check: arcade $version needs ${BASH_REMATCH[1]} ${BASH_REMATCH[2]}, which the release lacks" >&2; missing=1; }
		fi
	done < <(tr ',' '\n' <<<"$depends" | sed 's/^ *//; s/ *$//')
	[ "$missing" -eq 0 ] || exit 1
fi

work=$(mktemp -d)
chown _apt "$work" 2>/dev/null || true
cd "$work"
apt-get download -o Acquire::Retries=5 "${wanted[@]}"
set -- ./*.deb
[ "$#" -eq "${#wanted[@]}" ] || { echo "apt-check: downloaded $# of ${#wanted[@]} packages" >&2; exit 1; }
echo "apt-check: apt verified the release and downloaded its ${#wanted[@]} packages"
