# Release

How a push to `main` becomes a signed apt repository and a base image on a GitHub release, what a
pull request checks on the way, and how to change that. The flow in one paragraph is in
[architecture.md#releases](architecture.md#releases); the tag and version mapping is in
[profile.md#release-tags-and-package-versions](profile.md#release-tags-and-package-versions).

| File | What it does |
|---|---|
| `.github/workflows/pipeline.yml` | The pipeline: version, the parts' workflows, key, repository, image, publish, verify |
| `release/version.py` | A release tag and its Debian version, as `key=value` lines for `$GITHUB_OUTPUT` |
| `release/assemble-repo.sh` | The flat apt repository from every `.deb` it is given |
| `release/make-key.sh` | This run's signing key: the public half in both forms, and on a pull request the encrypted handoff |
| `release/sign-repo.sh` | `InRelease` and `Release.gpg`, checked against this run's public key |
| `release/verify-repo.sh` | Checks a repository, local or at its release URL, as apt reads it |
| `release/apt-check.sh` | apt itself, in Debian trixie, reads a repository and downloads every package |
| `release/next-version.sh`, `release/.releaserc.json` | semantic-release's configuration and its version hook |
| `release/baseline-tag.sh` | The local `v0.0.0` baseline before the first release ([versions](#versions)) |
| `release/package.json`, `release/package-lock.json`, `release/.nvmrc` | semantic-release and its plugins, pinned; the Node.js major |
| `.github/actions/semantic-release/action.yml` | Node.js, the baseline tag, then semantic-release or its dry run: what `version` and `publish` run |
| `release/new-signing-key.sh` | Makes the stable signing key and stores it as a secret |

## The pipeline

`pipeline.yml` runs on every pull request and every push to `main`. Each job starts as soon as the
jobs it needs are done, so the run's length is its longest chain, not the sum of its steps
([decision 0002](decisions/0002-ci-build-graph.md) has the graph, the caches and why):

| Job | Needs | Runs on | Does |
|---|---|---|---|
| `version` | | ubuntu-24.04 | [Computes the version](#versions); decides whether this run publishes |
| `checks` | | `checks.yml` | Lint (the schema, docs links, actionlint, shellcheck) and every part's unit tests, once per push |
| `agent`, `platform` | `version` | their workflows | Build their packages at the release's Debian version (`debs-agent`, `debs-platform`); `platform` first checks [the kernel pin](platform.md#the-kernel-pin) |
| `emulators` | | its workflow | Builds or restores the emulator packages, one artifact per module (`debs-emulators-<module>`), at their own versions, then their install test |
| `key` | `version` | ubuntu-24.04 | Makes this run's [signing key](#signing); uploads its public half as `apt-pubkey` (and on a pull request the encrypted `apt-key-handoff`) |
| `repo` | `version`, `key`, `agent`, `platform`, `emulators` | ubuntu-24.04-arm | Downloads every `debs-*` artifact, [assembles](#the-apt-repository), [signs](#signing), verifies it, has apt read it over HTTP and [installs it as a cabinet does](#the-install-check); uploads `apt-repo` |
| `image` | `version`, `agent`, `key` | its workflow | Beside `repo`: builds the base image with this run's `debs-agent` and `apt-pubkey`; uploads `image` |
| `publish` | `version`, `checks`, `repo`, `image` | ubuntu-24.04 | On `main` only, and never while a check fails: [publishes](#publishing) every file of `apt-repo`, `apt-pubkey` and `image` as release assets |
| `verify` | `version`, `publish` | ubuntu-24.04-arm | [Verifies the published release](#verifying-a-release) at its download URL |
| `ci` | every job above | ubuntu-24.04 | Runs always; fails when any job failed or was cancelled, passes when jobs were skipped |

`key`, `repo` and `image` run whenever there is a version: always on a pull request, and on `main` only when
semantic-release finds a commit that calls for a release. Without one, `main` still builds the
packages (and so keeps the emulator cache warm) at `0.0.0~dev`. `publish` and `verify` run only on
`main`: a pull request builds and checks everything a release holds, signed with an ephemeral key,
and keeps it as the run's workflow artifacts (seven days), but publishes nothing. Only a published
release can be installed: a cabinet's apt source is a release's download URL.

`version` is one job for both events, its steps chosen by the event. GitHub skips a job whose
ancestors include a skipped job, however far back, unless its own `if` says otherwise; one version
job per event would leave one of them skipped on every run, and with it every job after `version`.
A job that must run on every event therefore never needs, directly or through other jobs, a job
that one event skips.

`ci` is the one status check a branch rule needs to require. A skipped job passes it, since `key`,
`repo`, `image`, `publish` and `verify` skip legitimately; an optional emulator module's failure is
absorbed inside `emulators.yml` ([modules known to fail](emulators.md#modules-known-to-fail)), so
`emulators` still reads as a success.

`version` runs semantic-release only on `main`, through the composite action
`.github/actions/semantic-release`, which `publish` uses too: it sets up Node.js (with npm's cache,
keyed by `release/package-lock.json`), runs `release/baseline-tag.sh` and then semantic-release, so
the order of the two lives in one place. A pull request's `version` is a shallow checkout and
`release/version.py` alone.

A newer push to a pull request cancels its older run, `checks` included (it runs inside the
pipeline's run and so shares its concurrency group). Runs on `main` queue instead; a run whose
commit is no longer `main`'s head when it reaches `publish` publishes nothing (semantic-release
refuses to release from a stale branch), and the newer run releases everything since.

## Versions

| Event | Tag | Debian version of arcade's own packages |
|---|---|---|
| Push to `main` | `vX.Y.Z` from semantic-release | `X.Y.Z` |
| Pull request 12, run 34 (built, never published) | `v0.1.0-pr.12.34` | `0.1.0~pr12.34` |

A pull request's build needs a version only to name its packages and image: it always uses the base
`0.1.0` (`PREVIEW_BASE` in `release/version.py`), so it never needs to know what the next release
will be, and its `~` sorts it below any release.

On `main`, the `version` job runs semantic-release in dry-run mode; its `verifyRelease` hook,
`release/next-version.sh`, writes the version it computed. The `publish` job runs it again for
real with `EXPECTED_VERSION` set, and the same hook fails the release before any tag is made if the
version differs from the one the packages were built with. semantic-release reads the Conventional
Commits since the last `vX.Y.Z` tag on `main` (it ignores any tag with a prerelease suffix): `fix` a
patch, `feat` a minor, `!` or `BREAKING CHANGE:` a major, other types nothing.

**The first release:** with no `vX.Y.Z` tag on `main`, semantic-release's first version would be
`1.0.0`. The composite action that both jobs run it through first runs `release/baseline-tag.sh`, which, while `main` has no
release tag, tags `main`'s root commit `v0.0.0` in the job's own checkout (never pushed), so the
first `feat` releases `0.1.0`. Once a release exists it does nothing; nobody pushes a tag by hand.

To bump semantic-release or a plugin: change the exact version in `release/package.json`, run
`npm install` in `release/`, and commit both files with `build(deps): upgrade semantic-release to <x>`.
`release/.nvmrc` holds the Node.js major that `actions/setup-node` installs.

## The apt repository

One release is one flat apt repository: every file is an asset of the release, so the repository's
directory is the release's download URL. A cabinet's apt source, written by the agent, is

```
Types: deb
URIs: https://github.com/mcurcio/arcade/releases/download/<tag>/
Suites: ./
Signed-By: /usr/share/keyrings/arcade-archive-keyring.gpg
```

With `Suites: ./` apt asks for `<URL>./InRelease` and `<URL>./Packages.gz` (the dot segment is
sent as is, and GitHub serves it), then `<URL><Filename>` for each package. `assemble-repo.sh`
therefore writes `Filename:` as the bare asset name, without the `./` that `apt-ftparchive` puts in
front of it.

`assemble-repo.sh <debian-version> <out> <dir>...` copies every `.deb` under the given directories
(the same package, version and architecture found twice must be the same file, and is kept once),
then writes `Packages`, `Packages.gz` and `Release` (`Origin`, `Label`, `Suite` and `Codename` all
`arcade`, `Version` the release's Debian version, and the size and hashes of both indexes).

### Asset names

GitHub changes an uploaded asset's name when it has characters outside `[A-Za-z0-9._-]`, and a
Debian version has `~` and `+`. Because apt fetches exactly the `Filename` that `Packages` names, every
`.deb` is copied under its safe name before it is indexed: `arcade_0.1.0~pr12.34_all.deb` becomes
`arcade_0.1.0.pr12.34_all.deb`, `arcade-lr-fceumm_1.2.3+arcade1_arm64.deb` becomes
`arcade-lr-fceumm_1.2.3.arcade1_arm64.deb`. The version inside each package is unchanged.
The `publish` job fails if GitHub names an uploaded asset differently, and if two artifacts hold the
same file name.

## Signing

Every run that has a version signs with one key, made first by the `key` job so that the image,
which bakes in the public half, need not wait for the repository:

| Run | Key |
|---|---|
| Push to `main` | The stable key from the repository secret `APT_SIGNING_KEY`; the `key` job fails at once without it |
| Pull request | An ephemeral key, made in the run |

`make-key.sh <pubkey-dir> [--handoff <file>]` writes the key's public half as
`arcade-archive-keyring.asc` (armored) and `arcade-archive-keyring.gpg` (binary: what `Signed-By:`
and the image take): the `apt-pubkey` artifact, which is also published as assets. With
`APT_SIGNING_KEY` set it imports that key, requires exactly one secret key and exports only its public
half; it refuses `--handoff`, so the stable private key is never written out. Without it, it
generates an Ed25519 key in a temporary GnuPG home (deleted on exit).

`APT_SIGNING_KEY=<key> sign-repo.sh <repo> <pubkey-dir>` signs `Release` twice, as `InRelease`
(clear-signed) and `Release.gpg` (detached, armored), with SHA-512 digests. It requires the key and
writes no public key: it checks both signatures with `gpgv` against `<pubkey-dir>`'s
`arcade-archive-keyring.gpg` alone, as apt will, and fails with "the signing key is not this run's
apt-pubkey" if they do not verify. Since the image's smoke check compares its keyring with the same
`apt-pubkey` ([image](image.md#what-the-smoke-check-proves)), the repository and the image provably
share one key.

An image trusts exactly the key its own run baked in. A release signed with a one-off key would
strand every card flashed from it at the next release, which is why `main` refuses to publish
without the stable key.

### The ephemeral key handoff

On a pull request the `repo` job must sign with the key the `key` job made. `make-key.sh --handoff`
writes the ephemeral private key only encrypted (`gpg --symmetric`, AES256) with a passphrase the
`key` job draws at random (`openssl rand -hex 32`). The ciphertext is the artifact `apt-key-handoff`,
kept one day, GitHub's minimum; the passphrase travels only as a job output to the same run's `repo`
job, which masks it, decrypts the key into a shell variable and signs in the same step, so the
plaintext key never touches a disk. Nothing trusts that key except the same pull request's
unpublished image artifact. (Without the handoff, `image` would wait for `repo` again, about two to
three minutes more per pull request: [decision 0002](decisions/0002-ci-build-graph.md).)

### Who may read the stable key

The stable key is read only when the event is a push to `main`, by `key` (to export its public
half) and `repo` (to sign); a pull request's workflow never sees it, so nothing a pull request
builds can be installed by a cabinet that trusts it. A collaborator who can push a branch could
still change `pipeline.yml` to read the secret; to close that, move `APT_SIGNING_KEY` into a GitHub
environment that only `main` may deploy to, and name the environment on the `key` and `repo` jobs.

### The stable signing key

Run this once, on a trusted machine, with `gh` signed in as someone who may set the repository's
secrets:

```bash
release/new-signing-key.sh
```

It generates an Ed25519 key without a passphrase in a temporary GnuPG home, stores the armored
private key as the repository secret `APT_SIGNING_KEY` (`gh secret set`), and leaves two files in the
current directory: `arcade-archive-key.secret.asc` (store it offline, then delete it) and
`arcade-archive-keyring.asc` (the public key). The next release from `main` is signed with it, and
its image bakes it in. Set it before the first merge to `main`: without it the `key` job fails
the release run within its first minute.

Images trust the key they were built with, so changing the key later means reflashing every cabinet:
keep the private key backed up.

## Publishing

On `main`, semantic-release (`@semantic-release/github`) creates the tag and the release and uploads
every file in `release/assets/`. It comments on no issue or pull request. Releases are never
deleted: a cabinet's profile names one, and its apt source is that release's download URL.

Until `1.0.0`, every release is marked as a GitHub prerelease: semantic-release's GitHub plugin marks
only releases from prerelease branches, so the `publish` job sets the flag on a `0.x` release once it
exists. A cabinet names its release exactly, so the flag changes nothing on a cabinet; it only keeps
`0.x` releases from being shown as GitHub's latest.

The `publish` job then checks that the release exists with exactly the gathered assets, under their own
names ([asset names](#asset-names)).

## Verifying a release

```bash
release/verify-repo.sh <URL or directory> <keyring>
```

checks, fetching every file from the URL exactly as apt builds it: `InRelease`'s signature and
`Release.gpg`'s over `Release` against the key, that both say the same, the size and SHA-256 of
`Packages` and `Packages.gz` against the signed `Release`, and for every `Packages` entry that its
`Filename` is a bare asset name and the file at that URL has the listed size and SHA-256. The `repo`
job runs it on the assembled directory and the `verify` job on
`https://github.com/mcurcio/arcade/releases/download/<tag>/` after publishing.

`release/apt-check.sh <URL> <keyring> <version>` then lets apt do the same in a Debian trixie
container (whose apt verifies with `sqv`, as the cabinet's does): the release as the only source,
the agent's source line, `apt-get update` failing on any warning, and `apt-get download` of every
package at its listed version, `arcade-agent` at the release's version included. It also fails when
the `arcade` metapackage names an `arcade-*` package at an exact version the release does not hold
(the emulator packages carry their own versions: [the metapackage](platform.md#arcade)), since no
cabinet could then install the release. The `repo` job runs
it against a local HTTP server, the `verify` job against the published release. For an `https://`
URL it first installs `ca-certificates` from Debian, which the cabinet's OS has and the container
image lacks; apt cannot reach an `https://` server without it.

## The install check

`release/install-check.sh <URL> <keyring> <version> <profile>` is the one place every part's packages
meet before a card does. In an arm64 Debian trixie container with Raspberry Pi OS's archive added
(the emulator packages link against its libraries) and the agent's source line for the release, it
installs `arcade-agent` (as the base image does), then the agent's own transaction:
`arcade=<version>` and every `arcade-lr-*` core the release lists at its listed version, with the
agent's apt options and no recommends. It then checks that dpkg configured everything, that the user
`arcade` exists and owns `/opt/retropie/configs/all` (arcade-defaults' postinst ran before
arcade-retropie-config's trigger), that the frontend, the driver, the repair unit and both agent
timers are enabled, that `es_systems.cfg` lists the nine required systems, that RetroArch's main
config includes arcade's base settings first, that `systemd-analyze verify` passes on every
`arcade*` unit, and that the installed agent validates the example profile against the installed
schema and renders it (`render --dry-run`). The `repo` job runs it against the same local HTTP
server, before anything is published. It cannot run a converge (no systemd as PID 1, no mounts, no
ControlBlock) or show a screen: that is the hardware test's.

## Testing

```bash
python3 -I -m unittest discover -s release/tests -v   # needs dpkg-deb, apt-ftparchive (apt-utils), gpg, curl, jq
shellcheck release/*.sh
```

The tests build dummy `.deb` files with `~` and `+` in their versions, assemble, sign (with an
ephemeral key decrypted from `make-key.sh`'s handoff, and with a given key) and verify them, and
check that a tampered package, a tampered index, a missing package and the wrong key each fail. For
the keys: the handoff decrypts, with its passphrase only, to exactly the key whose public half
`apt-pubkey` holds, and `apt-pubkey` holds no secret packet; with a given key `make-key.sh` exports
only its public half and refuses `--handoff`; `sign-repo.sh` refuses to sign without a key and with
a key other than `apt-pubkey`'s. They compare fingerprints, never export bytes. A missing tool
fails the tests, naming it. `checks.yml` runs them as the `release` step of its `unit` job.

What only CI proves: the parts' real packages in one repository, the image, the upload to GitHub,
GitHub keeping every asset name, and apt reading the published release on arm64.
