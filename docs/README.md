# arcade documentation

Read in this order:

1. [Architecture](architecture.md): the layers on the cabinet, how it boots and converges, how a
   release is built, and which part owns what.
2. [The profile](profile.md): the reference for the one file a cabinet's owner writes.
3. [Decision 0001: the arcade architecture](decisions/0001-arcade-architecture.md): the requirements,
   the decisions, the alternatives rejected and what is still to prove on hardware.

Each part documents itself in `docs/<part>.md` as it is built: `agent.md`, `image.md`,
`platform.md`, `emulators.md` and `release.md`, plus `runbook-first-flash.md` for the first cabinet.

## Decision records

| Record | Subject |
|---|---|
| [0001](decisions/0001-arcade-architecture.md) | The arcade architecture: thin image, layered apt packages, a pulled profile |
