#!/usr/bin/env bash
# Signs an assembled repository (docs/release.md#signing): InRelease (clear-signed Release) and
# Release.gpg (detached, armored), and writes the public key as arcade-archive-keyring.asc (armored)
# and arcade-archive-keyring.gpg (binary, what Signed-By and the image's keyring take).
#
#   APT_SIGNING_KEY=<armored private key> release/sign-repo.sh <repo-dir> <pubkey-dir> --expect-fingerprint <FPR>
#   release/sign-repo.sh <repo-dir> <pubkey-dir>
#
# With --expect-fingerprint (a release: the committed stable key's fingerprint) it signs only with
# APT_SIGNING_KEY, and refuses an empty secret, more than one secret key, or any other key. Without
# it and with APT_SIGNING_KEY empty or unset it generates an ephemeral key that lives only in this
# run (a preview): the repository is still signed, and only an image baked with this run's public
# key trusts it. A private key never leaves the temporary GnuPG home, which is removed on exit.
set -euo pipefail

usage() { echo "usage: $0 <repo-dir> <pubkey-dir> [--expect-fingerprint <FPR>]" >&2; exit 2; }
[ "$#" -eq 2 ] || [ "$#" -eq 4 ] || usage
repo=$1 pubdir=$2 expect=""
if [ "$#" -eq 4 ]; then
	[ "$3" = --expect-fingerprint ] || usage
	expect=$(printf '%s' "$4" | tr 'a-f' 'A-F')
	[[ $expect =~ ^[0-9A-F]{40}$ ]] || { echo "sign-repo: $4 is not a 40-digit key fingerprint" >&2; exit 2; }
	# A release signed with any other key strands every cabinet that trusts the stable one.
	[ -n "${APT_SIGNING_KEY:-}" ] || { echo "sign-repo: --expect-fingerprint needs APT_SIGNING_KEY, which is empty" >&2; exit 1; }
fi
[ -f "$repo/Release" ] || { echo "sign-repo: $repo/Release is missing (run assemble-repo.sh first)" >&2; exit 1; }
command -v gpg >/dev/null || { echo "sign-repo: gpg is missing" >&2; exit 1; }

GNUPGHOME=$(mktemp -d)
export GNUPGHOME
cleanup() {
	gpgconf --kill all >/dev/null 2>&1 || true
	rm -rf "$GNUPGHOME"
}
trap cleanup EXIT
chmod 700 "$GNUPGHOME"
gpg_batch() { gpg --batch --no-tty --quiet "$@"; }

if [ -n "${APT_SIGNING_KEY:-}" ]; then
	printf '%s\n' "$APT_SIGNING_KEY" | gpg_batch --import
	echo "sign-repo: signing with APT_SIGNING_KEY"
else
	# Ed25519 with SHA-512 signatures: what apt's verifier (sqv on trixie) accepts by default.
	gpg_batch --passphrase '' --quick-gen-key "arcade ephemeral repository key (${GITHUB_RUN_ID:-local})" ed25519 sign never
	echo "sign-repo: APT_SIGNING_KEY is not set; signing with an ephemeral key for this run only"
fi

fingerprint=$(gpg_batch --with-colons --list-secret-keys | awk -F: '$1 == "fpr" { print $10; exit }')
[ -n "$fingerprint" ] || { echo "sign-repo: no secret key to sign with" >&2; exit 1; }
if [ "$(gpg_batch --with-colons --list-secret-keys | grep -c '^sec:')" -ne 1 ]; then
	echo "sign-repo: APT_SIGNING_KEY must hold exactly one secret key" >&2
	exit 1
fi
if [ -n "$expect" ] && [ "$fingerprint" != "$expect" ]; then
	echo "sign-repo: APT_SIGNING_KEY is $fingerprint, not the expected $expect (docs/release.md#signing)" >&2
	exit 1
fi

rm -f "$repo/InRelease" "$repo/Release.gpg"
sign=(gpg_batch --local-user "$fingerprint" --digest-algo SHA512 --pinentry-mode loopback --passphrase '')
"${sign[@]}" --clearsign --output "$repo/InRelease" "$repo/Release"
"${sign[@]}" --armor --detach-sign --output "$repo/Release.gpg" "$repo/Release"

mkdir -p "$pubdir"
# gpgv reads a --keyring without a slash from its own home: name the file by its full path.
pubdir=$(realpath "$pubdir")
gpg_batch --armor --export "$fingerprint" >"$pubdir/arcade-archive-keyring.asc"
gpg_batch --export "$fingerprint" >"$pubdir/arcade-archive-keyring.gpg"

# Check what was just written with the public key alone, as apt will.
gpgv --keyring "$pubdir/arcade-archive-keyring.gpg" "$repo/InRelease" 2>/dev/null
gpgv --keyring "$pubdir/arcade-archive-keyring.gpg" "$repo/Release.gpg" "$repo/Release" 2>/dev/null
echo "sign-repo: signed $repo with $fingerprint"
