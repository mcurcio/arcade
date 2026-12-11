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

work=$(mktemp -d)
chown _apt "$work" 2>/dev/null || true
cd "$work"
apt-get download -o Acquire::Retries=5 "${wanted[@]}"
set -- ./*.deb
[ "$#" -eq "${#wanted[@]}" ] || { echo "apt-check: downloaded $# of ${#wanted[@]} packages" >&2; exit 1; }
echo "apt-check: apt verified the release and downloaded its ${#wanted[@]} packages"
