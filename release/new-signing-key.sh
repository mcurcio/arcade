#!/usr/bin/env bash
# Creates the stable apt signing key and stores it as the repository secret APT_SIGNING_KEY
# (docs/release.md#the-stable-signing-key). Run it once, on a trusted machine, with gh signed in as
# someone who may set the repository's secrets:
#
#   release/new-signing-key.sh [owner/repo]          (default mcurcio/arcade)
#
# The key is made in a temporary GnuPG home that is removed on exit. It leaves two files in the
# current directory: arcade-archive-key.secret.asc, the private key (store it offline, then delete
# it: losing it means every cabinet must be reflashed to trust a new key), and
# arcade-archive-keyring.asc, the public key, which is then committed as
# release/keys/arcade-archive-keyring.asc: releases sign only with the key it names.
set -euo pipefail
repo=${1:-mcurcio/arcade}
for tool in gpg gh; do
	command -v "$tool" >/dev/null || { echo "new-signing-key: $tool is missing" >&2; exit 1; }
done
for file in arcade-archive-key.secret.asc arcade-archive-keyring.asc; do
	[ ! -e "$file" ] || { echo "new-signing-key: $file exists; move it away first" >&2; exit 1; }
done

GNUPGHOME=$(mktemp -d)
export GNUPGHOME
trap 'gpgconf --kill all >/dev/null 2>&1 || true; rm -rf "$GNUPGHOME"' EXIT
chmod 700 "$GNUPGHOME"

# No passphrase: the secret store guards it, and CI signs unattended (release/sign-repo.sh).
gpg --batch --quiet --passphrase '' --quick-gen-key "arcade archive signing key" ed25519 sign never
fingerprint=$(gpg --batch --with-colons --list-secret-keys | awk -F: '$1 == "fpr" { print $10; exit }')
(umask 077 && gpg --batch --armor --export-secret-keys "$fingerprint" >arcade-archive-key.secret.asc)
gpg --batch --armor --export "$fingerprint" >arcade-archive-keyring.asc
gh secret set APT_SIGNING_KEY --repo "$repo" <arcade-archive-key.secret.asc
echo "new-signing-key: APT_SIGNING_KEY set on $repo; key $fingerprint"
echo "new-signing-key: store arcade-archive-key.secret.asc offline, then delete it"
echo "new-signing-key: commit arcade-archive-keyring.asc as release/keys/arcade-archive-keyring.asc"
