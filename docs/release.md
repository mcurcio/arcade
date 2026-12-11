# Release

How a push to `main` becomes a signed apt repository and a base image on a GitHub release, what a
pull request checks on the way, and how to change that. The flow in one paragraph is in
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
| `release/next-version.sh`, `release/.releaserc.json` | semantic-release's configuration and its version hook |
| `release/baseline-tag.sh` | The local `v0.0.0` baseline before the first release ([versions](#versions)) |
| `release/package.json`, `release/package-lock.json`, `release/.nvmrc` | semantic-release and its plugins, pinned; the Node.js major |
| `.github/actions/semantic-release/action.yml` | Node.js, the baseline tag, then semantic-release or its dry run: what `version` and `publish` run |
| `release/new-signing-key.sh` | Makes the stable signing key and stores it as a secret |
| `release/keys/arcade-archive-keyring.asc` | The stable key's public half, committed: the one home of its fingerprint ([signing](#signing)) |
| `release/tools.Dockerfile`, `.github/actions/tools-container/` | The frozen toolchain own packages build in, and the action that loads or builds it ([reproducible bytes](#reproducible-bytes)) |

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
| `repo` | `version`, `agent`, `platform`, `emulators` | ubuntu-24.04-arm | Downloads every `debs-*` artifact, [assembles](#the-apt-repository), [signs](#signing) it with a key it makes or imports, verifies it, has apt read it over HTTP and [installs it as a cabinet does](#the-install-check); uploads `apt-repo` and `apt-pubkey` |
| `image` | `version`, `agent`, `repo` | its workflow | Builds the base image with this run's `debs-agent` and `repo`'s `apt-pubkey`; uploads `image` |
| `publish` | `version`, `checks`, `repo`, `image` | ubuntu-24.04 | On `main` only, and never while a check fails: [publishes](#publishing) every file of `apt-repo`, `apt-pubkey` and `image` as release assets |
| `verify` | `version`, `publish` | ubuntu-24.04-arm | [Verifies the published release](#verifying-a-release) at its download URL |
| `ci` | every job above | ubuntu-24.04 | Runs always; fails when any job failed or was cancelled, passes when jobs were skipped |

Every run builds and checks everything: a release at its `vX.Y.Z`, any other run as a preview at
its build id's version ([versions](#versions)), `main` included when no commit calls for a release.
`publish` and `verify` run only for a release on `main`: a preview builds and checks everything a release holds, signed with an ephemeral key,
and keeps it as the run's workflow artifacts (seven days), but publishes nothing. Only a published
release can be installed: a cabinet's apt source is a release's download URL.

`version` is one job for both events, its steps chosen by the event. GitHub skips a job whose
ancestors include a skipped job, however far back, unless its own `if` says otherwise; one version
job per event would leave one of them skipped on every run, and with it every job after `version`.
A job that must run on every event therefore never needs, directly or through other jobs, a job
that one event skips.

`ci` is the one status check a branch rule needs to require. A skipped job passes it, since `repo`,
`image`, `publish` and `verify` skip legitimately; an optional emulator module's failure is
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

| Flavor | When | Tag | Debian version of arcade's own packages |
|---|---|---|---|
| release | a push to `main` that semantic-release calls a release | `vX.Y.Z` from semantic-release | `X.Y.Z` |
| preview | every pull request; a push to `main` with no release due (built, never published) | `v0.1.0-pr.c<build id>` | `0.1.0~prc<build id>` |

A preview needs a version only to name its packages and image: it always uses the base `0.1.0`
(`PREVIEW_BASE` in `release/version.py`), so it never needs to know what the next release will be,
and its `~` sorts it below any release. Its suffix is the **build id**: the first 12 hex digits of
the SHA-256 of a canonical JSON (sorted keys) of everything arcade's own packages are built from
(`release/version.py id` prints it):

- the git blob id (`git ls-files -s`) of every tracked file under `agent/` and `packages/`, except
  tests, caches and build output (the emulators part's `NOT_INPUTS` rule, plus `dist`);
- `schema/profile.schema.json`, `release/version.py` and the frozen toolchain,
  `release/tools.Dockerfile` ([reproducible bytes](#reproducible-bytes));
- the output of `packages/emulator-depends.py` (the emulator versions the metapackage names);
- `.github/workflows/agent.yml` and `.github/workflows/platform.yml`, whose build steps (flags,
  environment, the package loop) change the bytes. `pipeline.yml` passes the builds only the
  version and the epoch, which both come from `version.py`, so it is not an input.

On a pull request it is computed on the merge commit. The same inputs therefore always get the same
version, which is what lets a preview's packages and image be cached by version. A unit test fails
if a file a package ships is one the id ignores. The older form `v0.1.0-pr.<PR>.<run>` stays valid in the schema, since one such tag was
published, and sorts below every build-id preview.

### Reproducible bytes

A version must never name two different builds, so the same build id must give the same bytes
whenever it is built again (a cache entry evicted, another run). Three things hold it:

- **A frozen toolchain.** `agent.yml` and `platform.yml` build inside
  [`release/tools.Dockerfile`](../release/tools.Dockerfile)'s container: Debian trixie at a pinned
  image digest (`ARG TRIXIE`), its apt reading `snapshot.debian.org` at a pinned time
  (`ARG SNAPSHOT`) instead of the archive of the day. The file alone fixes every tool and library,
  and it is an input of the build id. The composite action
  [`.github/actions/tools-container`](../.github/actions/tools-container/action.yml) loads it from
  its cache entry or builds it. `ARG TRIXIE` is also the one home of the bare trixie that the
  install checks run in.
- **A fixed epoch.** The pipeline passes `SOURCE_DATE_EPOCH`: `PREVIEW_EPOCH` (a constant in
  `version.py`) for a preview, the release commit's committer time for a release. The changelog
  date and every file time in the package come from it.
- **No build path in the bytes.** dpkg's `fixfilepath` strips it, and the driver's upstream
  (ControlBlockService2) is fetched by full commit.

To move the toolchain (a new trixie point release, a security fix in a build tool), change
`TRIXIE` or `SNAPSHOT` in that file: every own package then gets a new build id.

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
`.deb` is copied under its safe name before it is indexed: `arcade_0.1.0~prc0123456789ab_all.deb` becomes
`arcade_0.1.0.prc0123456789ab_all.deb`, `arcade-lr-fceumm_1.2.3+arcade1_arm64.deb` becomes
`arcade-lr-fceumm_1.2.3.arcade1_arm64.deb`. The version inside each package is unchanged.
The `publish` job fails if GitHub names an uploaded asset differently, and if two artifacts hold the
same file name.

## Signing

`sign-repo.sh <repo> <pubkey-dir>` signs `Release` twice, as `InRelease` (clear-signed) and
`Release.gpg` (detached, armored), with SHA-512 digests, and writes the public key as
`arcade-archive-keyring.asc` (armored) and `arcade-archive-keyring.gpg` (binary: what `Signed-By:`
and the image take). Both go in the `apt-pubkey` artifact and are published as assets. It then checks
both signatures with `gpgv` and the public key alone.

| Flavor | Key | Its public half |
|---|---|---|
| release (a push to `main`) | The stable key from the repository secret `APT_SIGNING_KEY`, which must have the committed fingerprint; the run fails without it | Committed as [`release/keys/arcade-archive-keyring.asc`](../release/keys/arcade-archive-keyring.asc), its one home: the fingerprint is derived from it wherever it is needed |
| preview | An ephemeral key, made in the job that signs | Only in the run's `apt-pubkey` |

`sign-repo.sh <repo> <pubkey-dir> --expect-fingerprint <FPR>` is a release's form: it signs only
with `APT_SIGNING_KEY` and refuses an empty secret, a secret holding more than one key, or any key
but the one with that fingerprint. Without the flag and without the secret it makes an ephemeral
key (Ed25519, in a temporary GnuPG home that is deleted on exit) and only its public half leaves the
job. A preview's key is made in `repo`, the job that signs: a preview has no secret to protect a
private key on its way to another job, and anything passed between jobs (a job output in a step's
`env:` or `run:`, an artifact) can be read by anyone in this public repository's logs and artifacts
([decision 0002](decisions/0002-ci-build-graph.md)). Every repository is signed either way, and an
image trusts exactly the key of its own run's repository.

The rules: CI never publishes a private key, and no private key is in any artifact, output, cache
or log. The stable key is read only on a push to `main`, and only by the release's `repo` job: the
secret is passed by an expression that is empty unless the event is a push to `main` and the plan
says release. A release signed with a one-off key would strand every card flashed from it at the
next release, which is why `main` refuses to publish without the stable key.

Guards that keep the committed public key and the secret in step:

- `repo` signs a release with `--expect-fingerprint` of the committed key;
- a release image bakes the committed key, and its smoke check passes the same fingerprint
  ([what the smoke check proves](image.md#what-the-smoke-check-proves));
- `verify` checks that the published `arcade-archive-keyring.gpg` has the committed fingerprint;
- [the install check](#the-install-check) fails if any arcade package ships a keyring apt trusts.

Pull requests never get the stable key, so nothing a pull request builds can be installed by a
cabinet that trusts it. A collaborator who can push a branch could still change `pipeline.yml` to read the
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
`arcade-archive-keyring.asc` (the public key). Commit the public key as
`release/keys/arcade-archive-keyring.asc` in the same change: releases sign only with the key whose
fingerprint that file holds, and their images bake it. The committed key is the one release
`v0.1.0` published; check its fingerprint against the offline copy (`gpg --show-keys`).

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
`arcade*` unit, that no arcade package ships a file under `/usr/share/keyrings`,
`/etc/apt/trusted.gpg.d` or `/etc/apt/keyrings`, and that the installed agent validates the example profile against the installed
schema and renders it (`render --dry-run`). The `repo` job runs it against the same local HTTP
server, before anything is published. It cannot run a converge (no systemd as PID 1, no mounts, no
ControlBlock) or show a screen: that is the hardware test's.

## Testing

```bash
python3 -I -m unittest discover -s release/tests -v   # needs dpkg-deb, apt-ftparchive (apt-utils), gpg, curl, jq
shellcheck release/*.sh
```

The tests build dummy `.deb` files with `~` and `+` in their versions, assemble, sign (with an
ephemeral key, with a given key, and refusing a release's wrong or empty key) and verify them, and check that a tampered package, a tampered
index, a missing package and the wrong key each fail. A missing tool
fails the tests, naming it. `checks.yml` runs them as the `release` step of its `unit` job.

What only CI proves: the parts' real packages in one repository, the image, the upload to GitHub,
GitHub keeping every asset name, and apt reading the published release on arm64.
