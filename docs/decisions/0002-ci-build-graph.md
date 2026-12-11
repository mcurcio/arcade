# 0002: The CI build graph

- Status: accepted, 2026-12-11, for the first phase below; the second and third phases are planned.
- Deciders: the cabinet's owner.

How the pipeline runs today is [release.md#the-pipeline](../release.md#the-pipeline); this record
says why it is shaped so, what it replaced and what was rejected. The product requirements it keeps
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

The image waited for the repository only for `apt-pubkey`, which the repository job made as a
side effect of signing; it never read the repository itself.

Requirements that stay, whatever the graph: a pull request builds and checks everything a release
holds and publishes nothing; `main` publishes semantic-release's `vX.Y.Z` (a `0.x` as a prerelease)
with every asset; the stable key `APT_SIGNING_KEY` is required on `main` and never visible to a pull
request's workflow; `release/baseline-tag.sh` runs before semantic-release; the install check and
the published-release verify run; the image trusts its own run's key; emulator packages are versioned
`<upstream>+arcade<N>` and rebuilt only when their inputs change; arm64 builds run on
`ubuntu-24.04-arm`.

## Decision

1. **A graph, declared in `pipeline.yml`.** Each part keeps its reusable workflow; `pipeline.yml`
   says which job needs which, and each job starts as soon as what it reads exists.
2. **The key first.** A new `key` job makes the run's signing key right after `version`
   ([release.md#signing](../release.md#signing)), so the image needs only `agent` and `key` and builds
   beside the repository. On a pull request the ephemeral private key reaches `repo` only
   encrypted, as a one-day artifact whose passphrase is a job output of the same run
   ([the handoff](../release.md#the-ephemeral-key-handoff)). `sign-repo.sh` then checks its
   signatures against `key`'s `apt-pubkey`: the repository and the image provably share one key.
   The stable-key rules do not change.
3. **Checks once, inside the pipeline, gating publish.** `checks.yml` is called by `pipeline.yml`
   (two jobs: lint, and one unit-test step per part); the parts' own `test` jobs are gone. `publish`
   needs `checks`.
4. **One required status check.** `ci` runs always, after every job, and fails only when a job
   failed or was cancelled; skipped jobs pass it.
5. **Caches that a cancel cannot poison** (below), and no merged emulator artifact.
6. **semantic-release in one composite action**, `.github/actions/semantic-release`, run by
   `version` (dry run, on `main` only) and `publish`.

### The job graph

```mermaid
flowchart LR
  version --> agent & platform & key
  checks
  plan --> build["build ×15"] --> install["install test"]
  subgraph emulators
    plan
    build
    install
  end
  agent --> image
  key --> image
  key --> repo
  agent --> repo
  platform --> repo
  install --> repo
  checks --> publish
  repo --> publish
  image --> publish
  publish --> verify
  verify --> ci
  checks -.-> ci
```

`version`, `checks` and `emulators` start at once. `repo` needs every emulator job, the install test
included (a `needs` on a called workflow waits for all of its jobs); that is off a pull request's
longest chain, which is now `version` → `agent` → `image`. `ci` needs every job (dotted: only some
edges drawn). `publish` and `verify` run only on `main`.

### Caches

| Cache | Key | Invalidated by | Saved |
|---|---|---|---|
| Emulator packages | restore `emulators-v1-<module>-<RetroPie commit[:12]>-<upstream>+arcade<N>-<inputs16>` exactly or as the prefix `<that>-`; save `<that>-<run id>-<attempt>` | the RetroPie-Setup pin, the module's version or revision, its `modules.json` entry, any recipe file, the platform: the [inputs lock](../emulators.md#versions-and-the-inputs-lock), unchanged | only by a job that built the module |
| pip (lint) | `actions/setup-python`'s own: OS, Python version, the hash of `scripts/requirements-checks.txt` | a change to that file | by setup-python |
| npm (semantic-release) | `actions/setup-node`'s own, on `release/package-lock.json` | a change to the lock | by setup-node, on `main` only (a pull request runs no Node.js) |

The emulator key ends with a fixed-length hash, so its prefix matches nothing but its own run-suffixed
entries; every entry under it holds a build of the same inputs at the same version, so any match is
a valid hit. The exact key still finds the entries saved before this change, so nothing rebuilds for
it. Pull requests read `main`'s entries; `main` never reads a pull request's, and rebuilds what a
merged pull request built. The budget is about 0.5 GB of GitHub's 10 GB: about 0.3 GB of emulator
packages per generation, under 0.1 GB each for pip and npm (and, in the second phase, about 0.1 GB
for the image tool).

### Expected effect

| Run | Before | After this phase | After the later phases |
|---|---|---|---|
| Pull request, every emulator from the cache | ~11.5 min | ~4.7 min | ~4.4 min |
| Pull request, one emulator built (~3.5 min) | ~10–11 min | ~6.5 min | ~6.5 min |
| Release from `main`, emulators unchanged | ~13 min | ~7 min | ~6.7 min |
| `main`, every emulator built | ~19 min | ~15 min | ~14 min |
| Runner time per pull request push | ~46 runner-min | ~35 | ~35 |

On a typical pull request, off the longest chain: `key` done at about 0:30, `checks` 1:30,
`platform` 1:40, the emulator install test 2:10, `repo` 3:20.

## Later phases

**Second phase** (a pull request of its own): the emulator `plan` job looks up the published
releases (`vX.Y.Z`, not drafts, newest first) and, for each module, the first asset named
`<package>_<safe version>_<arch>.deb` ([asset names](../release.md#asset-names)). A build job then
takes that published file, else the cache, else builds; only a build saves to the cache, and the job
summary says which. The published bytes are canonical for their version: today an evicted cache
entry (seven idle days, or the 10 GB limit) is rebuilt under the same version with different
branch-head fetches and archive state ([what is pinned](../emulators.md#what-is-pinned)). Any failure
of the lookup falls through to the cache or a build. The lookup is inline in `emulators.yml`, never
in `emulators/tools`, which is an input of every module. Also a cache of the rpi-image-gen tool tree
in `image.yml`, keyed by the runner's OS, architecture and image version and rpi-image-gen's pinned
commit; never its downloads, root filesystem or image, which are "Raspberry Pi OS of the day" and
carry the run's agent and key.

**Third phase** (the owner's decision, with the next intentional emulator bump, since each item
changes an input and needs `pins.py bump --all`): the emulator build container's `debian:trixie`
pinned by digest in one file under `emulators/build`, which the pipeline and the platform workflow
read too; a shallow or blobless pre-fetch of the pinned module sources (retroarch's clone from 331 s
to under a minute); ccache through the build container, its directory cached per module and saved
from `main` only.

## Rejected alternatives

| Alternative | Why not |
|---|---|
| `image` keeps waiting for `repo` (no key handoff) | Safe and simple, but two to three minutes more on every pull request. It stays the fallback if the handoff is not wanted |
| A prebuilt builder image | Freezes the Debian archive (a change of what a build means), its gain is off the longest chain, and pushing it to GHCR from a pull request would publish |
| A matrix of only the cache misses, with a collect job | Cache entries are bound to their paths and can be evicted between plan and collect, and it gains no wall time |
| A marker that skips the install test when nothing changed | No gain on a pull request, and it drops a check against the live archive |
| An apt cache for the runners' tools | Little to gain against the cost of keeping it right |
| Moving `APT_SIGNING_KEY` into a `release` environment now | Right, and the next step, but the owner's to make: it needs the environment created and an `environment:` expression tested on a pull request first |

## Consequences

- One run per push, one status check (`ci`) to require, and no release while a check fails.
- On a pull request an ephemeral private key now leaves its job, encrypted, for one day; nothing
  trusts it but that pull request's unpublished image. The stable key is still read only on a push
  to `main`, now by `key` (its public half) and `repo`.
- A release with no stable key fails in the `key` job, in about half a minute instead of six.
- `repo` still waits for the emulator install test: deliberate, and off a pull request's longest
  chain.
- The branches that only `main` runs (the stable key in `key`, `publish` needing `checks`) are first
  exercised at the merge; the release tests cover `make-key.sh`'s stable-key path beforehand.
