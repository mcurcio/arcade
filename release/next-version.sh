#!/usr/bin/env bash
# semantic-release's verifyRelease step (.releaserc.json, docs/release.md#versions): receives the
# version it computed for main and
#   - writes it to $NEXT_VERSION_FILE when that is set (the pipeline's version job, a dry run);
#   - fails when $EXPECTED_VERSION is set and differs (the publish job), so a release whose packages
#     were built under one version is never published under another.
set -euo pipefail
[ "$#" -eq 1 ] || { echo "usage: $0 <version>" >&2; exit 2; }
version=$1
if [ -n "${NEXT_VERSION_FILE:-}" ]; then
	printf '%s\n' "$version" >"$NEXT_VERSION_FILE"
fi
if [ -n "${EXPECTED_VERSION:-}" ] && [ "$version" != "$EXPECTED_VERSION" ]; then
	echo "next-version: semantic-release computed $version, but this run built $EXPECTED_VERSION" >&2
	exit 1
fi
echo "next-version: $version"
