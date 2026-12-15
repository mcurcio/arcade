# AGENTS.md

This file guides coding agents and contributors working in this repository: how to build, test and
change it, and where each fact is written down. What arcade is and how it works is in `docs/`.

## Where things are documented

| What | Where |
|---|---|
| What it is, licences, the systems and their cores | [README.md](README.md) |
| The layers, the boot and converge flows, the release flow, who owns what | [docs/architecture.md](docs/architecture.md) |
| Why it is built this way, the owner's requirements, the rejected alternatives, what hardware must still prove | [docs/decisions/0001-arcade-architecture.md](docs/decisions/0001-arcade-architecture.md) |
| Why CI is a graph of jobs and caches what it proved (the keys themselves: [docs/release.md](docs/release.md#caches-and-proofs)) | [docs/decisions/0002-ci-build-graph.md](docs/decisions/0002-ci-build-graph.md) |
| How a cabinet's logins and the archive key change after the first flash (proposed, not built) | [docs/decisions/0003-trust-and-access.md](docs/decisions/0003-trust-and-access.md) |
| The profile: every field, the order overrides resolve in, the schema subset, paths on the device | [docs/profile.md](docs/profile.md) |
| The profile contract itself | [schema/profile.schema.json](schema/profile.schema.json) |
| Each part: how it works and how to change it | `docs/<part>.md` (agent, image, platform, emulators, release), listed in [docs/README.md](docs/README.md) |

Rules for the docs:

- **Every fact has one home.** Point at the page that holds it (by heading anchor) rather than repeat it.
  A change to the code changes the page that describes it in the same commit.
- **The schema is the contract.** A change to `schema/profile.schema.json` changes
  [docs/profile.md](docs/profile.md), `examples/profile.example.json` and the test profiles in
  `schema/tests/` in the same commit.
- `python3 scripts/check-links.py` must pass: every relative link and anchor resolves.

## Repository layout

Each part owns only its paths.

| Path | Holds | Part |
|---|---|---|
| `README.md`, `LICENSE`, `AGENTS.md`, `CLAUDE.md` | Front matter | foundation |
| `docs/README.md`, `docs/architecture.md`, `docs/profile.md`, `docs/decisions/` | Library docs and decision records | foundation |
| `schema/profile.schema.json`, `schema/tests/` | The profile contract and its test profiles | foundation |
| `examples/profile.example.json` | A generic profile that must validate | foundation |
| `scripts/` | Repository-wide checks (`check-schema.py`, `check-links.py`) and their tests | foundation |
| `agent/` | `arcade-agent`: source, tests, `debian/` | agent |
| `image/` | rpi-image-gen config and layers, cloud-init seed templates, `arcade.conf`, the smoke check and the boot test (`image/tests/boot/`) | image |
| `packages/arcade-controlblock/`, `packages/arcade-defaults/`, `packages/arcade/` | Platform and defaults packages | platform |
| `emulators/` | RetroPie-Setup pin, module list, build and debhelper packaging | emulators |
| `release/` | apt repository assembly, the release assets and their SHA256SUMS, signing, version computation | release |
| `.github/workflows/checks.yml` | Lint, unit tests, docs links; called by `pipeline.yml` | foundation (parts add steps) |
| `.github/workflows/<part>.yml`, `.github/workflows/pipeline.yml` | Each part's reusable workflow; the pipeline that calls them as a job graph | that part; release |
| `.github/actions/semantic-release/` | The composite action that runs semantic-release for `pipeline.yml` | release |
| `docs/<part>.md` | Each part's own documentation | that part |

## Build and test

Nothing in this repository builds on the developer's machine to produce a cabinet: packages and the
image build in GitHub Actions on `ubuntu-24.04-arm`. Locally, run the checks:

```bash
pip install -r scripts/requirements-checks.txt        # pinned jsonschema and actionlint
python3 scripts/check-schema.py                       # schema valid, in the subset; example and tests behave
python3 scripts/check-links.py                        # relative links and anchors in every .md
python3 -m unittest discover -s scripts/tests         # the check scripts' own tests
actionlint                                            # the workflows (and shellcheck over their run: blocks)
```

A part's own checks (its unit tests, shellcheck, package builds) are listed in its `docs/<part>.md`
and run in CI through `.github/workflows/checks.yml` (lint and unit tests) or its own workflow
(builds).

## Conventions

- **Public repository.** Never commit anything about a particular cabinet's home: no IP addresses,
  hostnames, share paths, user names, keys or profile URLs. Examples use obviously generic values
  (`nas.example`, `/srv/roms`, the documentation range `192.0.2.0/24`). No ROMs, BIOS files or game
  data, anywhere.
- **Conventional Commits** (`feat:`, `fix:`, `build(deps):`, `ci:`, `docs:`); releases are computed
  from them by semantic-release when a pull request merges to `main`.
- **The agent uses Python 3's standard library only**, and Debian's `python3` only: L0 holds nothing else.
  It validates profiles with its own validator, which implements exactly
  [the schema subset](docs/profile.md#the-schema-subset); `scripts/check-schema.py` keeps the schema
  inside it.
- **Pins.** GitHub Actions are pinned by commit SHA with the tag in a comment; Python packages for CI
  by exact version in a requirements file; upstream sources (RetroPie-Setup, ControlBlockService2) by
  full commit.
- **Comments say why** and cite the library doc that holds the rule, never a review or a step number.
