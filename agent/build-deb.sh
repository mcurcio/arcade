#!/bin/sh
# Build arcade-agent_<version>_all.deb (docs/agent.md#the-debian-package).
#
#   agent/build-deb.sh [VERSION] [OUTDIR]
#
# VERSION is the Debian version (a release's, as docs/profile.md#release-tags-and-package-versions
# maps it: 1.4.0, 0.1.0~prc0123456789ab); default $ARCADE_VERSION, else 0.0.0~dev. OUTDIR defaults to
# agent/dist. The build runs on a copy of agent/ so the tree never holds a version or build output.
# Needs build-essential, dpkg-dev, debhelper and python3. ARCADE_SKIP_TESTS=1 skips the unit tests
# (for a CI job that has just run them).
set -eu

here=$(cd "$(dirname "$0")" && pwd)
version=${1:-${ARCADE_VERSION:-0.0.0~dev}}
outdir=${2:-$here/dist}

case $version in
	[0-9]*) ;;
	*) echo "build-deb.sh: version must start with a digit: $version" >&2; exit 2 ;;
esac
if printf '%s' "$version" | grep -q '[^0-9A-Za-z.+~]'; then
	echo "build-deb.sh: not a Debian version without a revision: $version" >&2
	exit 2
fi

# The tests compare the agent with schema/ and examples/, so they run here, in the repository.
if [ -z "${ARCADE_SKIP_TESTS:-}" ]; then
	(cd "$here" && python3 -I -B -m unittest discover -s tests -t . -q)
fi

work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
src=$work/arcade-agent-$version
mkdir -p "$src"
(cd "$here" && tar --exclude=__pycache__ --exclude=dist -cf - .) | (cd "$src" && tar -xf -)

# Reproducible: the changelog date is the last commit's, or SOURCE_DATE_EPOCH if given.
epoch=${SOURCE_DATE_EPOCH:-$(git -C "$here" log -1 --format=%ct 2>/dev/null || echo 0)}
date=$(date -u -R -d "@$epoch")
cat >"$src/debian/changelog" <<CHANGELOG
arcade-agent ($version) unstable; urgency=medium

  * Built from mcurcio/arcade for release version $version.

 -- arcade <noreply@example.invalid>  $date
CHANGELOG

(cd "$src" && SOURCE_DATE_EPOCH=$epoch dpkg-buildpackage --build=all -us -uc)
mkdir -p "$outdir"
cp "$work/arcade-agent_${version}_all.deb" "$outdir/"
echo "$outdir/arcade-agent_${version}_all.deb"
