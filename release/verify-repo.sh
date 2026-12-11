#!/usr/bin/env bash
# Verifies a release's flat apt repository the way apt reads it (docs/release.md#verifying-a-release):
#
#   release/verify-repo.sh <base> <keyring.gpg|.asc>
#
# <base> is the directory apt's source line names: an https:// release download URL
# (https://github.com/mcurcio/arcade/releases/download/<tag>/), a file:// URL or a local directory.
# Every file is fetched from <base><name>, as apt asks for it, and checked:
#
#   - InRelease's signature against the key, and Release.gpg's over Release, which must say the same;
#   - Packages and Packages.gz against the size and SHA-256 the signed Release lists, and each other;
#   - every Packages entry: its Filename is a bare asset name, and the file's size and SHA-256 match.
#
# Needs curl, gpgv and gzip.
set -euo pipefail

[ "$#" -eq 2 ] || { echo "usage: $0 <base URL or directory> <keyring>" >&2; exit 2; }
base=$1 keyring=$2
for tool in curl gpgv gzip sha256sum; do
	command -v "$tool" >/dev/null || { echo "verify-repo: $tool is missing" >&2; exit 1; }
done
case "$base" in
http://* | https://* | file://*) ;;
*) base="file://$(realpath "$base")" ;;
esac
base="${base%/}/"

work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
fail() { echo "verify-repo: $*" >&2; exit 1; }

# gpgv takes a binary keyring; an armored one is dearmored first.
if grep -q 'BEGIN PGP PUBLIC KEY BLOCK' "$keyring"; then
	mkdir -m 700 "$work/gnupg"
	gpg --batch --no-tty --quiet --homedir "$work/gnupg" --dearmor --output "$work/keyring.gpg" "$keyring"
else
	cp "$keyring" "$work/keyring.gpg"
fi

# --path-as-is: request exactly the URL apt builds, without curl tidying it. For the source line's
# Suites "./" apt asks for <base>./InRelease and <base>./Packages.gz, dot segment included, and for
# <base><Filename> for a package (docs/release.md#the-apt-repository).
fetch() { curl --fail --silent --show-error --location --path-as-is --retry 5 --retry-all-errors --output "$2" "$base$1" || fail "cannot fetch $base$1"; }

mkdir "$work/get"
for name in InRelease Release Release.gpg Packages Packages.gz; do
	fetch "./$name" "$work/get/$name"
done

gpgv --keyring "$work/keyring.gpg" --output "$work/Release.signed" "$work/get/InRelease" 2>"$work/gpgv.log" ||
	{ cat "$work/gpgv.log" >&2; fail "InRelease is not signed by the key in $keyring"; }
gpgv --keyring "$work/keyring.gpg" "$work/get/Release.gpg" "$work/get/Release" 2>"$work/gpgv.log" ||
	{ cat "$work/gpgv.log" >&2; fail "Release.gpg is not a signature of Release by the key in $keyring"; }
cmp -s "$work/Release.signed" "$work/get/Release" || fail "InRelease and Release say different things"

# The SHA256 section of the signed Release: " <sum> <size> <name>" lines.
listed() {
	awk -v want="$1" '
		/^[^ ]/ { in_sha = ($0 == "SHA256:") ; next }
		in_sha && $3 == want { print $1, $2; found = 1 }
		END { exit !found }' "$work/Release.signed"
}
check_file() { # <file> <expected sha256> <expected size> <what>
	local sum size
	sum=$(sha256sum "$1" | cut -d' ' -f1)
	size=$(stat -c %s "$1")
	[ "$size" = "$3" ] || fail "$4: size $size, expected $3"
	[ "$sum" = "$2" ] || fail "$4: SHA-256 $sum, expected $2"
}
for name in Packages Packages.gz; do
	read -r sum size < <(listed "$name") || fail "the signed Release does not list $name"
	check_file "$work/get/$name" "$sum" "$size" "$name"
done
gzip -dc "$work/get/Packages.gz" | cmp -s - "$work/get/Packages" || fail "Packages.gz does not hold Packages"

# One "<Filename> <Size> <SHA256> <Package>" line per stanza.
awk '
	function flush() { if (pkg != "") print (file == "" ? "-" : file), (size == "" ? "-" : size), (sum == "" ? "-" : sum), pkg; pkg = file = size = sum = "" }
	/^$/ { flush(); next }
	/^Package: / { pkg = $2 }
	/^Filename: / { file = $2 }
	/^Size: / { size = $2 }
	/^SHA256: / { sum = $2 }
	END { flush() }' "$work/get/Packages" >"$work/entries"

count=0
while read -r file size sum package; do
	if [ "$file" = - ] || [ "$size" = - ] || [ "$sum" = - ]; then
		fail "$package: its Packages entry lacks Filename, Size or SHA256"
	fi
	# A release's assets are one flat directory whose names GitHub keeps as given.
	[[ "$file" =~ ^[A-Za-z0-9._-]+\.deb$ ]] || fail "$package: Filename $file is not a bare asset name"
	fetch "$file" "$work/package.deb"
	check_file "$work/package.deb" "$sum" "$size" "$file"
	count=$((count + 1))
done <"$work/entries"
[ "$count" -gt 0 ] || fail "Packages lists no packages"
echo "verify-repo: InRelease and Release.gpg signed by the key; Packages, Packages.gz and $count packages match at $base"
