#!/usr/bin/env bash
# Makes this run's apt signing key and writes its public half (docs/release.md#signing):
# arcade-archive-keyring.asc (armored) and arcade-archive-keyring.gpg (binary, what Signed-By and the
# image's keyring take), the artifact apt-pubkey that the image and the repository both read.
#
#   APT_SIGNING_KEY=<armored private key> release/make-key.sh <pubkey-dir>
#   APT_KEY_HANDOFF_PASS=<passphrase> release/make-key.sh <pubkey-dir> [--handoff <file>]
#
# With APT_SIGNING_KEY set (a release: the stable key) it exports only that key's public half, and
# refuses --handoff, so the stable private key is never written out. Without it, it generates an
# ephemeral key for this run only; with --handoff it also writes that key's private half encrypted
# (AES256) with APT_KEY_HANDOFF_PASS, for the same run's repository job to sign with
# (docs/release.md#the-ephemeral-key-handoff). The temporary GnuPG home is removed on exit.
set -euo pipefail

usage() { echo "usage: $0 <pubkey-dir> [--handoff <file>]" >&2; exit 2; }
[ "$#" -eq 1 ] || [ "$#" -eq 3 ] || usage
pubdir=$1 handoff=
if [ "$#" -eq 3 ]; then
	[ "$2" = --handoff ] || usage
	handoff=$3
fi
command -v gpg >/dev/null || { echo "make-key: gpg is missing" >&2; exit 1; }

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
	if [ -n "$handoff" ]; then
		echo "make-key: --handoff is refused with APT_SIGNING_KEY: the stable key is never written out" >&2
		exit 1
	fi
	printf '%s\n' "$APT_SIGNING_KEY" | gpg_batch --import
	if [ "$(gpg_batch --with-colons --list-secret-keys | grep -c '^sec:')" -ne 1 ]; then
		echo "make-key: APT_SIGNING_KEY must hold exactly one secret key" >&2
		exit 1
	fi
	echo "make-key: the public half of APT_SIGNING_KEY"
else
	if [ -n "$handoff" ] && [ -z "${APT_KEY_HANDOFF_PASS:-}" ]; then
		echo "make-key: --handoff needs APT_KEY_HANDOFF_PASS" >&2
		exit 1
	fi
	# Ed25519 with SHA-512 signatures: what apt's verifier (sqv on trixie) accepts by default.
	gpg_batch --passphrase '' --quick-gen-key "arcade ephemeral repository key (${GITHUB_RUN_ID:-local})" ed25519 sign never
	echo "make-key: APT_SIGNING_KEY is not set; an ephemeral key for this run only"
fi

fingerprint=$(gpg_batch --with-colons --list-secret-keys | awk -F: '$1 == "fpr" { print $10; exit }')
[ -n "$fingerprint" ] || { echo "make-key: no secret key" >&2; exit 1; }

mkdir -p "$pubdir"
gpg_batch --armor --export "$fingerprint" >"$pubdir/arcade-archive-keyring.asc"
gpg_batch --export "$fingerprint" >"$pubdir/arcade-archive-keyring.gpg"

if [ -n "$handoff" ]; then
	mkdir -p "$(dirname "$handoff")"
	# The plaintext private key only ever passes through this pipe; the passphrase through fd 3.
	(umask 077 && gpg_batch --armor --export-secret-keys "$fingerprint" |
		gpg_batch --symmetric --cipher-algo AES256 --pinentry-mode loopback --passphrase-fd 3 \
			--output "$handoff" 3<<<"$APT_KEY_HANDOFF_PASS")
	echo "make-key: wrote the encrypted handoff $handoff"
fi
echo "make-key: key $fingerprint"
