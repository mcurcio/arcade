#!/usr/bin/env bash
# Signs an assembled repository (docs/release.md#signing): InRelease (clear-signed Release) and
# Release.gpg (detached, armored), with the key in APT_SIGNING_KEY, then checks both signatures
# against this run's public key, the apt-pubkey that make-key.sh wrote and the image bakes in.
#
#   APT_SIGNING_KEY=<armored private key> release/sign-repo.sh <repo-dir> <pubkey-dir>
#
# A release passes the stable key and a pull request its run's ephemeral key, decrypted from the key
# job's handoff. The key lives only in a temporary GnuPG home, which is removed on exit.
set -euo pipefail

[ "$#" -eq 2 ] || { echo "usage: APT_SIGNING_KEY=<key> $0 <repo-dir> <pubkey-dir>" >&2; exit 2; }
repo=$1 pubdir=$2
[ -f "$repo/Release" ] || { echo "sign-repo: $repo/Release is missing (run assemble-repo.sh first)" >&2; exit 1; }
[ -n "${APT_SIGNING_KEY:-}" ] || { echo "sign-repo: APT_SIGNING_KEY is not set (make-key.sh makes this run's key)" >&2; exit 1; }
[ -f "$pubdir/arcade-archive-keyring.gpg" ] || { echo "sign-repo: $pubdir/arcade-archive-keyring.gpg is missing (make-key.sh writes it)" >&2; exit 1; }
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

printf '%s\n' "$APT_SIGNING_KEY" | gpg_batch --import
echo "sign-repo: signing with APT_SIGNING_KEY"
if [ "$(gpg_batch --with-colons --list-secret-keys | grep -c '^sec:')" -ne 1 ]; then
	echo "sign-repo: APT_SIGNING_KEY must hold exactly one secret key" >&2
	exit 1
fi
fingerprint=$(gpg_batch --with-colons --list-secret-keys | awk -F: '$1 == "fpr" { print $10; exit }')

rm -f "$repo/InRelease" "$repo/Release.gpg"
sign=(gpg_batch --local-user "$fingerprint" --digest-algo SHA512 --pinentry-mode loopback --passphrase '')
"${sign[@]}" --clearsign --output "$repo/InRelease" "$repo/Release"
"${sign[@]}" --armor --detach-sign --output "$repo/Release.gpg" "$repo/Release"

# Check what was just written with this run's public key alone, as apt and the image will: the
# repository and the image then provably share one key (docs/release.md#signing).
# gpgv reads a --keyring without a slash from its own home: name the file by its full path.
keyring=$(realpath "$pubdir/arcade-archive-keyring.gpg")
if ! gpgv --keyring "$keyring" "$repo/InRelease" 2>/dev/null ||
	! gpgv --keyring "$keyring" "$repo/Release.gpg" "$repo/Release" 2>/dev/null; then
	echo "sign-repo: the signing key is not this run's apt-pubkey ($keyring)" >&2
	exit 1
fi
echo "sign-repo: signed $repo with $fingerprint"
