#!/bin/sh
# Fetch ControlBlockService2 at its pinned commit, with the submodules the driver builds from
# (docs/platform.md#controlblockservice2). The commit is the pin's one home; its submodules are
# pinned by that commit's gitlinks. googletest (upstream's own unit tests) is not fetched, nor its
# bundled jsoncpp: system-jsoncpp.patch builds it against Debian's libjsoncpp instead, as Debian
# policy asks of a library Debian ships (lintian's embedded-library).
#
#   packages/arcade-controlblock/fetch-upstream.sh DIR
#
# Bump: set COMMIT to the new full commit, run packages/build-deb.sh arcade-controlblock, and read
# the changes to src/controlblock/app/PowerSwitch.cpp, src/lib/mcp23s17/ and the arcade gamepad
# against docs/platform.md#controlblock-facts.
set -eu

URL=https://github.com/petrockblog/ControlBlockService2
COMMIT=1a6337fec86932197567a1449946812165532ccd
SUBMODULES="src/lib/fmt src/lib/plog"

dir=${1:?usage: fetch-upstream.sh DIR}
if [ -e "$dir" ]; then
	echo "fetch-upstream.sh: $dir exists" >&2
	exit 2
fi
git init -q "$dir"
git -C "$dir" remote add origin "$URL"
git -C "$dir" fetch -q --depth 1 origin "$COMMIT"
git -C "$dir" -c advice.detachedHead=false checkout -q FETCH_HEAD
test "$(git -C "$dir" rev-parse HEAD)" = "$COMMIT"
# shellcheck disable=SC2086 # a list of paths
git -C "$dir" submodule update -q --init --depth 1 -- $SUBMODULES
# shellcheck disable=SC2086 # a list of paths
git -C "$dir" submodule status -- $SUBMODULES
git -C "$dir" apply --verbose "$(cd "$(dirname "$0")" && pwd)/system-jsoncpp.patch"
