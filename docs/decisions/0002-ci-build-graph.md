# 0002: The CI build graph

- Status: accepted when pull request 2 merges (proposed 2026-12-11), for rounds one and two below;
  the later phases are planned. Round one's key handoff was withdrawn the same day (see
  [rejected alternatives](#rejected-alternatives)); round two, the same day, makes versions,
  caches and checks content-addressed.
- Deciders: the cabinet's owner, by merging pull request 2.

How the pipeline runs today is [release.md#the-pipeline](../release.md#the-pipeline), and its cache
keys and their formulas are [release.md#caches-and-proofs](../release.md#caches-and-proofs); this
record says why it is shaped so, what it replaced and what was rejected. The product requirements it keeps
are [0001](0001-arcade-architecture.md)'s and [release.md](../release.md)'s.

## Context

The pipeline ran its jobs mostly in sequence, ran the unit tests three times per push, and could
lose its emulator cache to a cancelled run. Measured on the runs of the first pull request and of
`main` (job and step times from the Actions API):

| What | Measured |
|---|---|
| A pull request whose emulator packages all came from the cache | about 11.5 min from the run's creation to its last job |
| A release from `main`, emulators unchanged / every emulator built | about 13 min / about 19 min |
| Runner time per pull request push | about 46 runner-minutes, `checks.yml`'s ten jobs included |
| The longest chain on a pull request | `version` → `repo` (which waited for every emulator job and the install test) → `image` (about 4.5 min) → end |
| The unit tests | three times per push: `checks.yml`'s matrix, `agent.yml`'s and `platform.yml`'s `test` jobs |
| `checks.yml` | a separate workflow: a release could be published while a check failed |
| One cancelled run (`lr-mame2003-plus`) | cancelled while saving its cache entry, it held the module's key: seven later runs rebuilt the module and failed to save, about 23 runner-minutes in all, 3.4 min more on each pull request |
| The slowest cold builds | `retroarch` 620 s (331 s of it a full-history clone), `lr-fbneo` 574 s |

The image waits for the repository only for `apt-pubkey`, which the repository job makes as a
side effect of signing; it never reads the repository itself. It still waits: see the key handoff
under [rejected alternatives](#rejected-alternatives).

Requirements that stay, whatever the graph: a pull request builds and checks everything a release
holds and publishes nothing; `main` publishes semantic-release's `vX.Y.Z` (a `0.x` as a prerelease)
with every asset; the stable key `APT_SIGNING_KEY` is required on `main` and never visible to a pull
request's workflow; `release/baseline-tag.sh` runs before semantic-release; the install check and
the published-release verify run; the image trusts its own run's key; a version never names two
different builds; emulator packages are versioned `<upstream>+arcade<N>` and rebuilt only when their
inputs change; arm64 builds run on `ubuntu-24.04-arm`.

### Round two: what round one still cost

Measured on pull request 2's run 48837387600 and `main`'s run 48826760062, after round one:

| What | Measured |
|---|---|
| A pull request that changed nothing any package is built from | 8 min 10 s; every job ran: the image 178 s, the emulator install test 169 s, the repository 98 s, the platform packages 74 s |
| A release from `main` | 19 min: `main` cannot read entries a pull request saved, so every emulator was built again (retroarch 620 s, lr-fbneo 574 s); then the image 216 s, publish 86 s, verify 24 s |
| What each run repeated | the agent and platform packages under a new version (the run number was in it), the image (it trusted the run's key), every install check on bytes already checked |
| Release v0.1.0 | 28 assets: about 82 MB of emulator packages and a 186 MB image at `xz -6` |

A version that held the run number could never be cached: every run's packages were different
bytes by construction. And an evicted emulator entry was rebuilt under the same version with
different bytes, which the next release would publish.

## Decision

1. **A graph, declared in `pipeline.yml`.** Each part keeps its reusable workflow; `pipeline.yml`
   says which job needs which, and each job starts as soon as what it reads exists.
2. **The key stays where it signs.** `repo` makes (on a preview) or imports (on `main`) the
   run's signing key and uploads its public half ([release.md#signing](../release.md#signing)). The
   private key never leaves that job. (Round two: a release's image takes the committed public key
   and no longer waits; a preview's image waits only to have its key written in.)
3. **Checks once, inside the pipeline, gating publish.** `checks.yml` is called by `pipeline.yml`
   (two jobs: lint, and one unit-test step per part); the parts' own `test` jobs are gone. `publish`
   needs `checks`.
4. **One required status check.** `ci` runs always, after every job. (Round two: it holds each job
   to the plan, below.)
5. **Caches that a cancel cannot poison** (below), and no merged emulator artifact.
6. **semantic-release in one composite action**, `.github/actions/semantic-release`, run by
   `version` (dry run, on `main` only) and `publish`.

### Round two

7. **A preview's version is its build id** ([release.md#versions](../release.md#versions)):
   `v0.1.0-pr.c<id>`, the id a hash of every tracked input of arcade's own packages, the toolchain
   and the two workflows that build them. The same inputs give the same version, so the packages
   can be cached by it. The `c` keeps the identifier alphanumeric; previews sort below `0.1.0` and
   above the older `-pr.<PR>.<run>` form, and are unordered among themselves, which is harmless
   since the agent installs exactly the profile's release. A test fails if a shipped file is one
   the id ignores.
8. **Reproducible bytes** ([release.md#reproducible-bytes](../release.md#reproducible-bytes)): own
   packages build in a frozen trixie toolchain (an image digest and a `snapshot.debian.org`
   timestamp in one Dockerfile, which the build id covers) with a fixed `SOURCE_DATE_EPOCH`.
   Without the snapshot an evicted toolchain would rebuild from the archive of the day, and the
   same id would give other bytes. Two local builds were byte-identical; main's warm leg checks it
   on every release.
9. **One planner, exact keys, immutable entries, proofs**
   ([release.md#caches-and-proofs](../release.md#caches-and-proofs)): a `plan` job asks the REST API
   for the newest entry under each key and the jobs restore exactly that entry; every save is
   run-suffixed; a proof skips a check on exactly the bytes it passed on, and its key covers the
   code that runs the check, so a new check runs on the pull request that adds it. The plan checks
   every entry's `ref` itself, so no pull request (a fork included) can plant an entry `main` would
   choose and then fail to restore.
10. **A release proves everything itself.** It reads no proof, rebuilds its own packages (never a
    preview's bytes, which may be at another epoch), and reuses only `main`'s content-addressed
    emulator entries and the tools container. Its image bakes the committed stable public key, so
    it no longer waits for `repo`; `sign-repo.sh --expect-fingerprint`, the image's smoke check and
    `verify` hold the secret and the committed key together. A warm leg then saves the same packages
    as `main`'s previews for the next pull requests, and fails if a rebuild differs.
11. **A released emulator version is canonical, as a gate.** A module whose version a published
    release holds is fetched from it and verified with the committed stable key, ahead of any cache
    entry, never built again; and `repo` fails a release in which any emulator version a release
    published has other bytes, whichever path (a cached set included) brought them. Not knowing
    (GitHub unreachable, a release that does not verify) fails the job rather than build. Only
    `main`'s queued pushes save emulator entries in its scope, so a schedule beside a release cannot
    plant a second build of a new version
    ([emulators.md#from-a-published-release](../emulators.md#from-a-published-release)). This is
    round one's planned second phase, promoted: it ends "an evicted entry is rebuilt under the same
    version with different bytes".
12. **Emulators build only what no cached set holds**, and `collect` saves a set (and an index that
    names it) only when every module of the matrix is in it, so one set key names one content
    ([emulators.md#the-set-and-its-index](../emulators.md#the-set-and-its-index)).
13. **`ci` holds every job to the plan.** A job the plan said to run must succeed and a release must
    pass every gate, so a planning bug that skips a gate fails the check instead of passing it.
14. **A boot test, cached like a check** (added 2026-12-12, at the owner's request for a real image
    boot in a VM in CI): `image-boot` boots the image in QEMU beside `repo`
    ([image.md#the-boot-test](../image.md#the-boot-test)) and gates `ci` and a release's `publish`.
    A preview boots its cached image entry and saves a proof keyed by that exact entry and the
    test's own code, so an unchanged image costs nothing; a release always boots its artifact; the
    warm leg boots the warm image so the next pull requests find its proof. The test's code lives
    under `image/tests/boot/`, which no image key counts, so changing it re-runs the boot and never
    rebuilds the image. The boot job itself is in `image.yml`, which the image key does count, so
    editing that job rebuilds the image too. A preview boots the image before `trust`: the trusted
    image is a test artifact, never released.
15. **A schedule** (Monday and Thursday) re-earns every proof against the live archives, refreshes
    the entries before GitHub's seven idle days, and verifies the latest published release at its
    URL, so archive drift shows within days. It has its own concurrency group, so it never displaces
    a pending release.

Previews keep signing with a key made in the job that signs. Round two's design proposed a
committed preview signing key (a published private key that nothing published trusts), which
would let a preview's image be cached whole and skip the repository job entirely; it needs the
owner's explicit agreement and is not part of this change. Without it, a preview's cached image
is built with a placeholder key and `image-trust` writes the run's key in after `repo`, and `repo`
always signs, skipping only its apt and install checks on a proof.

### The job graph

```mermaid
flowchart LR
  plan --> agent & platform & build["emulators: build (misses)"]
  checks
  build --> collect --> install["emulators: install test"]
  agent --> image
  image --> boot["image-boot"]
  agent & platform & collect --> repo
  image & repo --> trust["image-trust (preview)"]
  checks & repo & image & boot & install --> publish --> verify
  plan -.release.-> warm["agent / platform / repo / image warm (preview)"]
```

`plan` and `checks` start at once; every other job waits for the plan and is skipped where an entry
or a proof covers it. On an unchanged pull request the longest chain is `plan` → `repo` (restore,
assemble, sign) → `image-trust`. On a release it is the slowest emulator module a release does not
already hold → `collect` → the install test → `publish`, or `image` (now beside `repo`). `ci` needs
every job (not drawn).

### Caches

The entries, their keys and the rules for saving, looking up and restoring them are
[release.md#caches-and-proofs](../release.md#caches-and-proofs); the emulator module key is round
one's, unchanged ([emulators.md#versions-and-the-inputs-lock](../emulators.md#versions-and-the-inputs-lock)).
Round one's emulator rule stays: an entry under a fixed-length key is any run's build of the same
inputs at the same version. Round two adds the tools container, own packages by build id, the
emulator set and its index, proofs and the preview image; about 85 MB each for the modules and the
set, 250 MB for the tools container and 250 MB per preview image, well inside GitHub's 10 GB.

### Expected effect

Round one's figures, measured: a pull request with every emulator from the cache 11.5 → 8.2 min; a
release with every emulator built about 19 min. Round two's are estimates from the measured step
times, to be measured cold and then warm on this pull request's own runs before anyone relies on
them:

| Run | Round one (measured) | Round two (estimated) |
|---|---|---|
| Pull request, nothing a package is built from changed | 8 min 10 s | about 3 min: `plan` (~20 s), `repo` restoring, assembling and signing (~1 min), `image-trust` (~1.5 min); `checks` (~1 min) beside them |
| Pull request that changes the agent | 8 min 10 s | about 6 min: the agent, then the image (~3.5 min at `xz -1`) and `image-trust` |
| Release, emulators unchanged | about 13 min | about 9 min: every gate runs for real, but the image no longer waits for `repo` and no emulator is built |
| `main` after a merge that built emulators on the pull request | about 19 min | as above: modules come from `main`'s entries or a release; only versions no release holds are built |

Measured cold on this pull request: run 48860957339 built the agent, the platform packages and the
preview image (`image` 2 min 55 s, `platform` 2 min 2 s) and took every emulator module from its
round-one entry; run 48862001228, the first green one, took those three from the previous run's
entries and collected the first emulator set: 3 min 54 s from push to result, 23 jobs, about 24
runner-minutes (each job rounded up to a minute), of which the 15 module restores were 15 and the
emulator install test 2.

Measured warm, with nothing a package is built from changed: run 48863345422 took 1 min 15 s from
push to result, 6 jobs and 6 runner-minutes (`plan`, `lint`, `unit tests`, `repo` 8 s, `image-trust`
35 s, `ci`). Every other stage hit: the agent, platform and image entries, the emulator set, and the
platform install, emulator install and repository proofs.
Measured warm again once `repo` checked every emulator version against the published releases
([emulators.md#from-a-published-release](../emulators.md#from-a-published-release)): run
48867491181 took 1 min 18 s from push to result, the same 6 jobs (`repo` 15 s, its released-bytes
check about 1 s; `image-trust` 28 s).

## Later phases

**Round one's second phase** is done in round two: the release-asset lookup for emulators (decision
11), and no rpi-image-gen tool-tree cache for previews, since the whole preview image is cached. What
remains of it: a cache of rpi-image-gen's tool tree for a release's image (about 60 s), keyed by the
runner's OS, architecture and image version and rpi-image-gen's pinned commit.

**Third phase** (the owner's decision, with the next intentional emulator bump, since each item
changes an input and needs `pins.py bump --all`): the emulator build container's `debian:trixie`
pinned by digest in one file under `emulators/build`; a shallow or blobless pre-fetch of the pinned
module sources (retroarch's clone from 331 s to under a minute); ccache through the build container,
its directory cached per module and saved from `main` only. For the same reason round two changes
nothing under `emulators/`: `emulators/tools` and `emulators/build` are inputs of every module, so
the set-key and miss logic lives in `release/ci-plan.py`, and the release fetch in
`release/fetch-released-deb.py`.

## Rejected alternatives

| Alternative | Why not |
|---|---|
| A `key` job first, so `image` builds beside `repo`, with a pull request's ephemeral private key handed to `repo` encrypted (a one-day artifact, its passphrase a job output) | Built and withdrawn the same day. A pull request has no secret, so the passphrase had to reach `repo` through a step's `env:` or `run:`, and the runner prints both, values included, before any `::add-mask::` runs: the passphrase was in the public log beside a downloadable artifact, so anyone could sign a repository that a pull request's image trusts. No other channel between jobs is private to the run. About 1.5 to 2 minutes more per pull request is the price |
| A prebuilt builder image | Overturned in round two, narrowed: a cached `docker save` of a Dockerfile pinned by digest and snapshot, not an image pushed to GHCR (which a pull request would publish). Freezing the archive is now the point: it makes a build id name one set of bytes |
| A matrix of only the cache misses, with a collect job | Overturned in round two: exact keys found by one planner, a consumer that fails "use Re-run all jobs" when an entry vanished and a producer that builds again, and a set saved only when complete answer the eviction risk; the gain is whole jobs on every pull request |
| A marker that skips the install test when nothing changed | Overturned in round two as proofs: a key over the exact entries and the code that checks them, never read by a release, and re-earned against the live archive twice a week by the schedule |
| Versions per part (the agent's own, the platform's own) | One tag and one version for all own packages is the product's contract; the install and smoke checks would test on a pull request a combination a release never ships |
| The build id written as two decimals in the old `-pr.<N>.<R>` form | It reads as a pull request and a run number, which it is not |
| The run number in the version | Different bytes on every run: nothing can be cached by it |
| Release runs looking up their own packages in the cache | An entry of the same tag and id can hold a build at another epoch, from a release run that never published because `main` moved; a release always builds them |
| A signing key derived from the build id, kept in a cache, or pushed to GHCR | Any of them hands a usable private key to whoever can read the cache or derive the id; the stable key stays a secret read only by the release's `repo` |
| Injecting the stable key by `secrets: inherit` into the reusable `repo.yml` | It would hand `APT_SIGNING_KEY` to the warm leg and every other caller; exactly one call passes it, by an expression that is empty unless the run is a release on `main` |
| A weekly refresh | It races GitHub's seven-day idle eviction; twice a week does not |
| An apt cache for the runners' tools | Little to gain against the cost of keeping it right |
| Moving `APT_SIGNING_KEY` into a `release` environment now | Right, and the next step, but the owner's to make: it needs the environment created and an `environment:` expression tested on a pull request first |

## Consequences

- One run per push, one status check (`ci`) to require, no release while a check fails, and no
  green check while a gate the plan said to run was skipped.
- Every private key stays in the job that signs; the stable key is read only on a push to `main`,
  by the release's `repo`, and its public half is committed and checked against the secret on every
  release.
- A pull request that changes no package input rebuilds nothing and re-runs no check whose exact
  inputs passed before; what it still does every time is sign its own repository and write its key
  into its image.
- A release meets the live archives in full on every gate; non-release runs may hide archive drift
  only until the next schedule (at most four days) or release.
- Owner decisions left open: the committed preview signing key (or keep this design), whether the
  schema widening should be a `feat:`, a `main`-only environment for `APT_SIGNING_KEY`, a tag
  ruleset refusing `v*-pr.*` and what to do with the published `v0.1.0-pr.1.6`, an optional upload of
  a preview image for hardware tests, and the schedule's cost (about 20 runner-minutes a run).
- What only the first runs can prove: exact restores and `cache-matched-key`, the REST API's prefix
  and `ref` filtering on merge refs and the `ref` field of each entry, whether a cancelled save is
  listed, `actions: read` on a fork's pull request, that a lookup does not refresh an entry, the
  tools on `ubuntu-24.04-arm`, byte-identical packages across runs and across a toolchain rebuild,
  the release fetch's signature check in CI, and `ci` failing on a deliberately mis-flagged job.
