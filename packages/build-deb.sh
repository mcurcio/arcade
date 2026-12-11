#!/bin/sh
# Build one of the platform packages (docs/platform.md#building).
#
#   packages/build-deb.sh PACKAGE [VERSION] [OUTDIR]
#
# PACKAGE is arcade, arcade-defaults or arcade-controlblock. VERSION is the Debian version (a
# release's, as docs/profile.md#release-tags-and-package-versions maps it: 1.4.0, 0.1.0~prc0123456789ab);
# default $ARCADE_VERSION, else 0.0.0~dev. OUTDIR defaults to packages/dist. The build runs on a copy
# of packages/PACKAGE, so the tree never holds a version, a fetched source or build output.
# ARCADE_SKIP_TESTS=1 skips packages/tests (for a CI job that has just run them).
#
# Needs build-essential, dpkg-dev, debhelper and python3; arcade-controlblock also needs git, cmake,
# libgpiod-dev and libjsoncpp-dev, and builds only for the architecture it runs on (arm64 for a cabinet).
set -eu

here=$(cd "$(dirname "$0")" && pwd)
repo=$(cd "$here/.." && pwd)
package=${1:?usage: packages/build-deb.sh PACKAGE [VERSION] [OUTDIR]}
version=${2:-${ARCADE_VERSION:-0.0.0~dev}}
outdir=${3:-$here/dist}

case $package in
	arcade | arcade-defaults | arcade-controlblock) ;;
	*) echo "build-deb.sh: unknown package: $package" >&2; exit 2 ;;
esac
case $version in
	[0-9]*) ;;
	*) echo "build-deb.sh: version must start with a digit: $version" >&2; exit 2 ;;
esac
if printf '%s' "$version" | grep -q '[^0-9A-Za-z.+~]'; then
	echo "build-deb.sh: not a Debian version without a revision: $version" >&2
	exit 2
fi

if [ -z "${ARCADE_SKIP_TESTS:-}" ]; then
	(cd "$repo" && python3 -I -B -m unittest discover -s packages/tests -q)
fi

work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
src=$work/$package-$version
mkdir -p "$src"
(cd "$here/$package" && tar --exclude=__pycache__ --exclude=upstream -cf - .) | (cd "$src" && tar -xf -)

case $package in
	arcade-defaults)
		# The schema is the contract (docs/profile.md); the release ships the repository's copy.
		cp "$repo/schema/profile.schema.json" "$src/profile.schema.json"
		;;
	arcade-controlblock)
		"$here/arcade-controlblock/fetch-upstream.sh" "$src/upstream"
		;;
	arcade)
		# The emulator packages carry their own versions, recorded in emulators/modules.json
		# (docs/emulators.md#versions-and-the-inputs-lock): the metapackage names exactly those.
		python3 -I "$here/emulator-depends.py" >"$src/debian/emulators.depends"
		;;
esac

# Reproducible: the changelog date is the last commit's, or SOURCE_DATE_EPOCH if given.
epoch=${SOURCE_DATE_EPOCH:-$(git -C "$here" log -1 --format=%ct 2>/dev/null || echo 0)}
date=$(date -u -R -d "@$epoch")
cat >"$src/debian/changelog" <<CHANGELOG
$package ($version) unstable; urgency=medium

  * Built from mcurcio/arcade for release version $version.

 -- arcade <noreply@example.invalid>  $date
CHANGELOG

# No -dbgsym packages: the artifact holds only the packages a cabinet installs.
(cd "$src" && SOURCE_DATE_EPOCH=$epoch DEB_BUILD_OPTIONS="noautodbgsym ${DEB_BUILD_OPTIONS:-}" \
	dpkg-buildpackage --build=binary -us -uc)
mkdir -p "$outdir"
for deb in "$work"/*.deb; do
	cp "$deb" "$outdir/"
	echo "$outdir/$(basename "$deb")"
done
