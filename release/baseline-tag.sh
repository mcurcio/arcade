#!/usr/bin/env bash
# Gives semantic-release a baseline when main has no release yet (docs/release.md#versions): with no
# vX.Y.Z tag its first version is 1.0.0, so this adds a local v0.0.0 tag on the root commit and the
# first feat releases 0.1.0. The tag stays in the job's checkout and is never pushed; once a release
# exists this does nothing.
#
#   release/baseline-tag.sh        (in a full clone: fetch-depth 0)
set -euo pipefail
if git tag --list 'v*' --merged HEAD | grep -qE '^v(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$'; then
	echo "baseline-tag: a release tag exists; nothing to do"
	exit 0
fi
roots=$(git rev-list --max-parents=0 HEAD)
[ "$(wc -l <<<"$roots")" -eq 1 ] || { echo "baseline-tag: HEAD has more than one root commit" >&2; exit 1; }
git tag v0.0.0 "$roots"
echo "baseline-tag: tagged v0.0.0 on $roots (local only)"
