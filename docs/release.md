# Release

How a pull request or a push to `main` becomes a signed apt repository and a base image on a GitHub
(pre)release, and how to change that. The flow in one paragraph is in
[architecture.md#releases](architecture.md#releases); the tag and version mapping is in
[profile.md#release-tags-and-package-versions](profile.md#release-tags-and-package-versions).

| File | What it does |
|---|---|
| `.github/workflows/pipeline.yml` | The pipeline: version, the parts' workflows, repository, image, publish, verify |
| `release/version.py` | A release tag and its Debian version, as `key=value` lines for `$GITHUB_OUTPUT` |
| `release/assemble-repo.sh` | The flat apt repository from every `.deb` it is given |
| `release/sign-repo.sh` | `InRelease` and `Release.gpg`, and the public key in both forms |
| `release/verify-repo.sh` | Checks a repository, local or at its release URL, as apt reads it |
| `release/apt-check.sh` | apt itself, in Debian trixie, reads a repository and downloads every package |
| `release/publish-prerelease.sh` | A pull request's prerelease through the REST API |
| `release/next-version.sh`, `release/.releaserc.json` | semantic-release's configuration and its version hook |
| `release/package.json`, `release/package-lock.json`, `release/.nvmrc` | semantic-release and its plugins, pinned; the Node.js major |
| `release/new-signing-key.sh` | Makes the stable signing key and stores it as a secret |

## The pipeline

`pipeline.yml` runs on every pull request and every push to `main`:

| Job | Runs on | Does |
|---|---|---|
| `version` | ubuntu-24.04 | [Computes the version](#versions); decides whether this run publishes |
| `agent`, `platform` | their workflows | Build their packages at the release's Debian version (`debs-agent`, `debs-platform`) |
| `emulators` | its workflow | Builds or restores the emulator packages (`debs-emulators`), at their own versions |
| `repo` | ubuntu-24.04-arm | Downloads every `debs-*` artifact, [assembles](#the-apt-repository), [signs](#signing), verifies it, has apt read it over HTTP and [installs it as a cabinet does](#the-install-check); uploads `apt-repo` and `apt-pubkey` |
| `image` | its workflow | Builds the base image with this run's `debs-agent` and `apt-pubkey`; uploads `image` |
| `publish` | ubuntu-24.04 | [Publishes](#publishing) every file of `apt-repo`, `apt-pubkey` and `image` as release assets |
| `verify` | ubuntu-24.04-arm | [Verifies the published release](#verifying-a-release) at its download URL |

`repo`, `image`, `publish` and `verify` run only when there is a version to release: always on a
pull request, and on `main` only when semantic-release finds a commit that calls for a release.
Without one, `main` still builds the packages (and so keeps the emulator cache warm) at `0.0.0~dev`.
A pull request from a fork builds everything but publishes nothing: its token cannot write and it
gets no secrets.

`version` is one job for both events, its steps chosen by the event. GitHub skips a job whose
ancestors include a skipped job, however far back, unless its own `if` says otherwise; one version
job per event would leave one of them skipped on every run, and with it every job after `version`.
A job that must run on every event therefore never needs, directly or through other jobs, a job
that one event skips.

A newer push to a pull request cancels its older run. Runs on `main` queue instead; a run whose
commit is no longer `main`'s head when it reaches `publish` publishes nothing (semantic-release
refuses to release from a stale branch), and the newer run releases everything since.

## Versions

| Event | Tag | Debian version of arcade's own packages |
|---|---|---|
| Pull request 12, run 34 | `v0.1.0-pr.12.34` | `0.1.0~pr12.34` |
| Push to `main` | `vX.Y.Z` from semantic-release | `X.Y.Z` |

Previews always use the base `0.1.0` (`PREVIEW_BASE` in `release/version.py`): the run number makes
every preview unique and newer runs sort higher, and a preview never needs to know what the next
release will be. A preview names its own exact version in the profile, and the agent installs
exactly that, so a preview sorting below a later release does no harm.

On `main`, the `version` job runs semantic-release in dry-run mode; its `verifyRelease` hook,
`release/next-version.sh`, writes the version it computed. The `publish` job runs it again for
real with `EXPECTED_VERSION` set, and the same hook fails the release before any tag is made if the
version differs from the one the packages were built with. semantic-release reads the Conventional
Commits since the last `vX.Y.Z` tag on `main` (prerelease tags are never on `main`'s history as
releases, and semantic-release ignores prerelease versions on a release branch): `fix` a patch, `feat`
a minor, `!` or `BREAKING CHANGE:` a major, other types nothing.

**Before the first release:** with no `v*` tag on `main`, semantic-release's first version is
`1.0.0`. For `0.1.0` instead, push a baseline tag on `main`'s first commit once, before the first merge:
`git tag v0.0.0 "$(git rev-list --max-parents=0 origin/main)" && git push origin v0.0.0`.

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
`publish-prerelease.sh` refuses any other name, and fails if GitHub names an uploaded asset
differently; the `publish` job also fails if two artifacts hold the same file name.

## Signing

`sign-repo.sh <repo> <pubkey-dir>` signs `Release` twice, as `InRelease` (clear-signed) and
`Release.gpg` (detached, armored), with SHA-512 digests, and writes the public key as
`arcade-archive-keyring.asc` (armored) and `arcade-archive-keyring.gpg` (binary: what `Signed-By:`
and the image take). Both go in the `apt-pubkey` artifact and are published as assets. It then checks
both signatures with `gpgv` and the public key alone.

| Run | Key |
|---|---|
| Push to `main`, `APT_SIGNING_KEY` set | The stable key from the repository secret |
| Push to `main`, `APT_SIGNING_KEY` not set | An ephemeral key, with a warning on the run |
| Pull request | Always an ephemeral key |

An ephemeral key is generated in the run (Ed25519, in a temporary GnuPG home that is deleted on
exit) and only its public half leaves the job. Every repository is signed either way, and an image
trusts exactly the key its own run baked in: a preview image trusts only its own preview repository,
so a cabinet flashed from a preview must name that preview's tag in its profile.

Pull requests never get the stable key, so no preview can be installed by a cabinet that trusts the
stable key. A collaborator who can push a branch could still change `pipeline.yml` to read the
secret; to close that, move `APT_SIGNING_KEY` into a GitHub environment that only `main` may deploy
to, and name the environment on the `repo` job.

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
its image bakes it in.

Images trust the key they were built with, so changing the key later means reflashing every cabinet:
keep the private key backed up. A cabinet flashed from an image signed by an ephemeral key (any
release before the secret exists) must be reflashed to follow later releases.

## Publishing

On a pull request, `publish-prerelease.sh <tag> <head-sha> <pr> <assets>` uses `gh api` with the
workflow's `GITHUB_TOKEN` (`contents: write`):

1. a release already at the tag (a rerun) is deleted;
2. a draft prerelease is created at the pull request's head commit, every asset is uploaded, and the
   draft is published, so the tag appears only with a complete set of assets;
3. every other release of the same pull request (`v*-pr.<pr>.<run>`), drafts of cancelled runs
   included, is deleted with its tag; only the newest run's stays, and every tag named in the
   repository variable `KEEP_PRERELEASES` (spaces or commas between tags). A pull request's last
   prerelease stays after it closes.

A card flashed from a preview image trusts only that prerelease's ephemeral key and names that tag
in its profile, so deleting its prerelease strands it: every converge fails at `apt-get update`
until it is reflashed. Before pushing to a pull request whose preview is on a card, keep its tag:
`gh variable set KEEP_PRERELEASES --body v0.1.0-pr.1.4` (and remove the variable when the card is
reflashed).

On `main`, semantic-release (`@semantic-release/github`) creates the tag and the release and uploads
every file in `release/assets/` (the same assets). It comments on no issue or pull request.

Either way the `publish` job then checks that the release exists with exactly the gathered assets.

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
ephemeral key and with a given key) and verify them, and check that a tampered package, a tampered
index, a missing package and the wrong key each fail. `publish-prerelease.sh` runs against
`release/tests/fake_gh.py`, a stand-in for `gh api` that keeps releases in a file. A missing tool
fails the tests, naming it. `checks.yml` runs them as the `release` entry of its `unit` matrix.

What only CI proves: the parts' real packages in one repository, the image, the upload to GitHub,
GitHub keeping every asset name, and apt reading the published release on arm64.
