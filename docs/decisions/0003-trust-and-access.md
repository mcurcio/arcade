# 0003: Trust and access after the first flash

- Status: proposed, 2026-12-15. Not built.
- Deciders: the cabinet's owner.
- Builds on [decision 0001](0001-arcade-architecture.md): R1 (one cabinet's settings kept apart from
  the product), R2 (reflash rarely), R3 (user, network and SSH key injected at flash time).

## Problem

After the first flash, a cabinet changes only through its profile and the release that profile
names. That holds for everything except two things:

- **Who can log in.** The admin's SSH keys come from `user-data` on the boot partition and are
  applied once, by cloud-init ([first boot](../image.md#first-boot)). Changing them means editing
  `user-data` on that cabinet and changing `meta-data`'s `instance-id`. That rerun also replaces the
  SSH host keys. No key can be revoked centrally.
- **Which repository key the cabinet trusts.** The archive's public key is baked into the base image
  and nowhere else, so changing it means reflashing every cabinet
  ([signing](../release.md#signing)).

The profile cannot simply take over the first, because it is not authenticated: the agent accepts
`http://` profiles and follows redirects, including from `https://` to `http://`. Today a forged
profile can do little, since the packages it names must come from the signed repository. A forged
profile that carried SSH keys would give whoever forged it a login with sudo.

## Decisions

1. **The split stays as it is.** The product (this repository: L0 to L3, the agent, the schema and
   the archive key) holds nothing about any one cabinet. A cabinet's own values live in two places
   only: the boot partition's cloud-init seed, for identity and the login that must always work, and
   the profile, for everything that changes later. No package reads either, and no package holds a
   cabinet's value. The archive key belongs to the product: it says who publishes releases, not
   which cabinet runs them, and a fork replaces it with its own.

2. **Access-granting fields are applied only from an authenticated profile.** A profile counts as
   authenticated when the URL it finally came from (after redirects) was `https://`, checked against
   the system's CA certificates and the host name, or `file://` on the boot partition, which is
   physically local. Fields that grant access (decision 3) are ignored, with a warning, in a profile
   from anywhere else, and the access the cabinet already has stays as it is. The rest of the
   profile is applied as today. The result line already reports the scheme (`profile_url_scheme`);
   it gains whether access was applied.

3. **The profile can add SSH keys, never take away the seed's.** A new `access` section lists admin
   users that already exist and their SSH public keys. The agent creates no user (cloud-init does),
   and refuses `arcade` and `root`. For each listed user it writes one managed file,
   `/etc/ssh/authorized_keys.d/<user>`, atomically, and deletes it when the user leaves the profile.
   One `sshd_config.d` drop-in adds that path to `AuthorizedKeysFile`, after
   `.ssh/authorized_keys`, and is checked with `sshd -t` before sshd reloads. The keys `user-data`
   put in the user's own `~/.ssh/authorized_keys` are never touched, so they remain the login that
   works when the network, the profile server or the profile is broken. Public keys are not secret;
   the profile can carry them.

4. **The archive key ships in a package, `arcade-archive-keyring`**, which `arcade` depends on at
   its own version. It takes over `/usr/share/keyrings/arcade-archive-keyring.gpg`, the path the
   image and the agent's apt source already use. Changing the key takes two releases: release N ships
   the old and the new key and is signed with the old one; release N+1 is signed with the new one and
   may drop the old. A cabinet must install N before N+1. The agent refuses, naming the reason, a
   release whose `Release.gpg` no key in the installed keyring verifies. Images built after the change
   bake the new key.

## Order

1. Point the cabinet's `arcade.conf` at the HTTPS URL of its profile. This needs no code: the agent
   already fetches `https://` with certificate checks.
2. Decision 2 in the agent, with tests for `http`, `https`, an `https`-to-`http` redirect and `file`.
3. Decision 3: the schema's `access` section, the agent's managed file and drop-in, and the
   profile's tests. A schema change, so [the profile](../profile.md), the example and
   `schema/tests/` change in the same commit.
4. Decision 4, before the key is ever changed.

## Rejected alternatives

| Alternative | Why not | What it would have cost |
|---|---|---|
| SSH keys in the profile, honoured from any transport | A forged `http://` profile, or a redirect to one, would grant a login with sudo | Anyone able to answer for the profile's host name on the network gets the cabinet |
| Signing the profile with a key on the cabinet | `https://` with the system's CAs already authenticates it, and any web server with a publicly trusted certificate can serve it; a second key to bake, rotate and protect | Another key that, like the archive key today, could only change by reflashing |
| Replacing the user's `~/.ssh/authorized_keys` from the profile | A bad profile, or a profile server that is down, would lock the owner out | The break-glass login R3 asks for |
| The agent creating admin users | cloud-init already does it from `user-data`, at flash time, with a password hash and sudo; two writers of `/etc/passwd` | Duplicate user management, and a profile that can mint sudo accounts |
| Keeping the key in the image only | Every key change is a reflash of every cabinet (against R2) | A trip to each cabinet, and no response to a leaked key short of that |
| One release that switches keys outright | Cabinets still holding only the old key could not verify it | Cabinets stranded until reflashed |

## Consequences

- A cabinet whose profile is served over plain HTTP keeps working, but gets no profile-managed
  access.
- Revoking a key the profile added is a profile change; revoking one `user-data` added still needs
  the cabinet (or a reflash). Keep the seed's key to one break-glass key.
- A cabinet that skips the release carrying both keys must be moved to it first; the agent's error
  says so.
- The base image's operating system packages still change only when it is reflashed; that is a
  separate question, not decided here.
