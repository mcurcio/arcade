#!/usr/bin/env bash
# Assembles one release's flat apt repository (docs/release.md#the-apt-repository): every .deb found
# under the given directories, under a file name GitHub keeps as an asset name, then Packages,
# Packages.gz and an unsigned Release. sign-repo.sh signs it.
#
#   release/assemble-repo.sh <debian-version> <out-dir> <deb-dir>...
#
# Needs dpkg-deb, apt-ftparchive (apt-utils) and gzip.
set -euo pipefail

usage() { echo "usage: $0 <debian-version> <out-dir> <deb-dir>..." >&2; exit 2; }
[ "$#" -ge 3 ] || usage
version=$1 out=$2
shift 2

for tool in dpkg-deb apt-ftparchive gzip sha256sum; do
	command -v "$tool" >/dev/null || { echo "assemble-repo: $tool is missing (apt-utils has apt-ftparchive)" >&2; exit 1; }
done

if [ -e "$out" ] && [ -n "$(ls -A "$out")" ]; then
	echo "assemble-repo: $out is not empty" >&2
	exit 1
fi
mkdir -p "$out"

# GitHub renames an asset whose name has a character outside [A-Za-z0-9._-] (a Debian version's ~ or
# +), and apt fetches the Filename that Packages names, so each file is copied under a name that is
# already safe: docs/release.md#asset-names.
safe_name() { printf '%s' "$1" | LC_ALL=C sed 's/[^A-Za-z0-9._-]/./g'; }

declare -A seen_name=() seen_id=()
count=0
while IFS= read -r -d '' deb; do
	package=$(dpkg-deb --field "$deb" Package)
	deb_version=$(dpkg-deb --field "$deb" Version)
	arch=$(dpkg-deb --field "$deb" Architecture)
	id="${package}_${deb_version}_${arch}"
	sum=$(sha256sum "$deb" | cut -d' ' -f1)
	# The same package from two artifacts (a merged artifact and its parts) is one file; two different
	# files claiming the same package, version and architecture is a broken release.
	if [ -n "${seen_id[$id]:-}" ]; then
		if [ "${seen_id[$id]}" != "$sum" ]; then
			echo "assemble-repo: two different files are $id: $deb and an earlier one" >&2
			exit 1
		fi
		continue
	fi
	name=$(safe_name "$id.deb")
	if [ -n "${seen_name[$name]:-}" ]; then
		echo "assemble-repo: $id and ${seen_name[$name]} would share the asset name $name" >&2
		exit 1
	fi
	seen_id[$id]=$sum
	seen_name[$name]=$id
	cp "$deb" "$out/$name"
	count=$((count + 1))
done < <(find "$@" -type f -name '*.deb' -print0 | sort -z)

if [ "$count" -eq 0 ]; then
	echo "assemble-repo: no .deb files under $*" >&2
	exit 1
fi

cd "$out"
# A flat repository: Filename is relative to the directory that holds Release, without the leading
# ./ apt-ftparchive writes, so apt asks for <release URL><name> (docs/release.md#the-apt-repository).
apt-ftparchive packages . | sed 's|^Filename: \./|Filename: |' >Packages
gzip -9n --keep Packages
apt-ftparchive \
	-o APT::FTPArchive::Release::Origin=arcade \
	-o APT::FTPArchive::Release::Label=arcade \
	-o APT::FTPArchive::Release::Suite=arcade \
	-o APT::FTPArchive::Release::Codename=arcade \
	-o "APT::FTPArchive::Release::Version=$version" \
	-o "APT::FTPArchive::Release::Description=arcade $version (https://github.com/mcurcio/arcade)" \
	release . >Release.new
mv Release.new Release
echo "assemble-repo: $count packages in $out"
