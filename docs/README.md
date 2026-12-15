# arcade documentation

Read in this order:

1. [Architecture](architecture.md): the layers on the cabinet, how it boots and converges, how a
   release is built, and which part owns what.
2. [The profile](profile.md): the reference for the one file a cabinet's owner writes.
3. [Decision 0001: the arcade architecture](decisions/0001-arcade-architecture.md): the requirements,
   the decisions, the alternatives rejected and what is still to prove on hardware.

Then each part, which documents how it works and how to change it:

| Part | Page | What it covers |
|---|---|---|
| image | [The base image](image.md) | L0: what the SD card image holds, the boot partition, first boot, building and checking it |
| agent | [The agent](agent.md) | `arcade-agent`: fetching and validating the profile, the converge steps, what it renders, its units |
| platform | [The platform packages](platform.md) | `arcade-controlblock`, `arcade-defaults` and the `arcade` metapackage; input mapping |
| emulators | [Emulators](emulators.md) | EmulationStation, RetroArch, runcommand and the cores as packages built from RetroPie-Setup |
| release | [Release](release.md) | versions, the signed flat apt repository, the pipeline and GitHub (pre)releases |

To flash and test a cabinet from a release, step by step: [the first-flash runbook](runbook-first-flash.md).

## Decision records

| Record | Subject |
|---|---|
| [0001](decisions/0001-arcade-architecture.md) | The arcade architecture: thin image, layered apt packages, a pulled profile |
| [0002](decisions/0002-ci-build-graph.md) | The CI build graph: jobs that start when their inputs exist, checks gating publish, content-addressed versions and caches, proofs that skip what was already checked |
| [0003](decisions/0003-trust-and-access.md) | Trust and access after the first flash (proposed): access fields only from an authenticated profile, profile-managed SSH keys that add to the seed's, the archive key in a package so it can rotate |
