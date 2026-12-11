# The frozen toolchain arcade's own packages build in (docs/release.md#reproducible-bytes): Debian
# trixie, as the cabinet's Raspberry Pi OS, at a pinned image digest, with apt reading
# snapshot.debian.org at a pinned time instead of the archive of the day. This file alone fixes every
# tool and library version, so a rebuild from it (say, after its cache entry was evicted) gives the
# same debhelper, compiler and lintian, and the same build id gives the same bytes.
#
# TRIXIE is also the one home of the bare Debian trixie that the install checks run in: the workflows
# read it from this line.
ARG TRIXIE=debian:trixie-20261123@sha256:3cda3ca472ce45507a5109c6a3907093e24d9ae67d55954c9a07a45665dafba2
FROM ${TRIXIE}
ARG SNAPSHOT=20261210T000000Z

# Check-Valid-Until no: a snapshot's Release files expire, and this one is meant to stay.
RUN rm -f /etc/apt/sources.list.d/debian.sources /etc/apt/sources.list \
 && printf '%s\n' \
      "Types: deb" \
      "URIs: http://snapshot.debian.org/archive/debian/${SNAPSHOT}/" \
      "Suites: trixie trixie-updates" \
      "Components: main" \
      "Check-Valid-Until: no" \
      "Signed-By: /usr/share/keyrings/debian-archive-keyring.gpg" \
      "" \
      "Types: deb" \
      "URIs: http://snapshot.debian.org/archive/debian-security/${SNAPSHOT}/" \
      "Suites: trixie-security" \
      "Components: main" \
      "Check-Valid-Until: no" \
      "Signed-By: /usr/share/keyrings/debian-archive-keyring.gpg" \
      > /etc/apt/sources.list.d/snapshot.sources \
 && apt-get -o Acquire::Retries=5 update -q \
 && DEBIAN_FRONTEND=noninteractive apt-get -o Acquire::Retries=5 install -y -q --no-install-recommends \
      build-essential debhelper dpkg-dev python3 git ca-certificates cmake libgpiod-dev libjsoncpp-dev lintian \
 && rm -rf /var/lib/apt/lists/* \
 && git config --system --add safe.directory /src
