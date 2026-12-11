"""The release's apt source, the install/remove plan, and the thin runner that executes it.

`plan_packages` is pure: from the release's package index, what dpkg has installed and the profile's
systems it computes exactly which `name=version` to install and which cores to remove. The rules
(docs/agent.md#packages) are enforced there, where tests can see them:

- only arcade's own packages (`arcade`, `arcade-*`) are ever named;
- every version installed is the one in the named release's repository, so a downgrade happens only
  to exactly the release the profile names;
- cores of systems the profile no longer lists are removed, nothing else is.
"""

from __future__ import annotations

import re
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from arcade_agent import systems, versions
from arcade_agent.paths import Paths
from arcade_agent.system import Runner

RELEASES = "https://github.com/mcurcio/arcade/releases/download"
OWN_PACKAGE = re.compile(r"^arcade(-[a-z0-9][a-z0-9.+-]*)?$")
APT_ENV = {"DEBIAN_FRONTEND": "noninteractive"}
# Keep the cabinet's edited conffiles and never ask: the agent runs with no one at the keyboard.
# Wait for another apt or dpkg run (an image's own timers, an admin) instead of failing at once.
LOCK = ["-o", "DPkg::Lock::Timeout=600"]
DPKG_OPTS = ["-o", "Dpkg::Options::=--force-confdef", "-o", "Dpkg::Options::=--force-confold"]


class PlanError(Exception):
    pass


def release_uri(tag: str) -> str:
    versions.package_version(tag)  # refuse anything that is not a release tag before it reaches a URL
    return f"{RELEASES}/{tag}/"


def source_text(tag: str, keyring: str) -> str:
    """deb822 for the release's flat repository (sources.list(5): a Suites ending in / and no
    Components is a flat repository)."""
    return (
        "# Written by arcade-agent from the profile's release; changed on every converge.\n"
        "Types: deb\n"
        f"URIs: {release_uri(tag)}\n"
        "Suites: ./\n"
        f"Signed-By: {keyring}\n"
    )


def parse_packages(text: str) -> dict[str, str]:
    """Package -> highest Version from a Packages index (deb822 stanzas)."""
    found: dict[str, str] = {}
    for stanza in re.split(r"\n\s*\n", text):
        fields: dict[str, str] = {}
        for line in stanza.splitlines():
            if line[:1] in (" ", "\t") or ":" not in line:
                continue
            key, value = line.split(":", 1)
            fields[key.strip()] = value.strip()
        name, version = fields.get("Package"), fields.get("Version")
        if name and version and (name not in found or versions.compare(version, found[name]) > 0):
            found[name] = version
    return found


def parse_installed(text: str) -> dict[str, str]:
    """Package -> Version from `dpkg-query -W -f '${Package}\\t${Version}\\t${db:Status-Abbrev}\\n'`,
    counting only packages that are installed (status `ii`, or half-configured states that a
    `dpkg --configure -a` will finish)."""
    found: dict[str, str] = {}
    for line in text.splitlines():
        parts = line.split("\t")
        if len(parts) < 3:
            continue
        name, version, status = parts[0].split(":")[0], parts[1], parts[2].strip()
        if version and len(status) >= 2 and status[1] in "iUFHWt":
            found[name] = version
    return found


@dataclass
class PackagePlan:
    install: list[tuple[str, str]] = field(default_factory=list)  # (name, version) to install or change
    remove: list[str] = field(default_factory=list)
    downgrade: bool = False

    @property
    def empty(self) -> bool:
        return not self.install and not self.remove

    def describe(self) -> list[str]:
        return [f"install {n}={v}" for n, v in self.install] + [f"remove {n}" for n in self.remove]


def plan_packages(tag: str, repo: dict[str, str], installed: dict[str, str],
                  wanted_systems: list[str]) -> PackagePlan:
    release_version = versions.package_version(tag)
    if repo.get("arcade") != release_version:
        found = repo.get("arcade", "none")
        raise PlanError(f"release {tag}'s repository has arcade {found}, expected {release_version}")

    wanted_cores = {c.package for s in wanted_systems for c in systems.cores_of(s)}
    missing = sorted(p for p in wanted_cores if p not in repo)
    if missing:
        raise PlanError(f"release {tag}'s repository lacks {', '.join(missing)}")

    # The meta package and the cores asked for, plus every own package already installed that the
    # release carries: naming them at the release's exact version lets apt move them all together,
    # also when the release is older than what is installed.
    targets = {"arcade"} | wanted_cores
    targets |= {n for n in installed if OWN_PACKAGE.match(n) and n in repo}
    targets -= systems.core_package_names() - wanted_cores

    result = PackagePlan()
    for name in sorted(targets):
        if not OWN_PACKAGE.match(name):
            raise PlanError(f"refusing to manage {name}: not one of arcade's packages")
        version = repo[name]
        current = installed.get(name)
        if current == version:
            continue
        if current is not None and versions.compare(version, current) < 0:
            result.downgrade = True
        result.install.append((name, version))
    result.remove = sorted(n for n in installed if n in systems.core_package_names() and n not in wanted_cores)
    return result


@dataclass
class Apt:
    runner: Runner
    paths: Paths

    def update(self) -> None:
        self.runner.run(["apt-get", *LOCK, "update"], env=APT_ENV)

    def installed(self) -> dict[str, str]:
        out = self.runner.run(
            ["dpkg-query", "-W", "-f", "${Package}\\t${Version}\\t${db:Status-Abbrev}\\n", "arcade", "arcade-*"],
            check=False,
        )
        return parse_installed(out.stdout)

    def repo_index(self, tag: str) -> dict[str, str]:
        """The named release's Packages index, as apt verified and stored it after `apt-get update`."""
        uri = release_uri(tag)
        out = self.runner.run(
            ["apt-get", "indextargets", "--format", "$(REPO_URI)\t$(FILENAME)", "Created-By: Packages"]
        )
        files = [line.split("\t", 1)[1] for line in out.stdout.splitlines()
                 if "\t" in line and line.split("\t", 1)[0].rstrip("/") + "/" == uri]
        if not files:
            raise PlanError(f"apt has no package index for {uri}; did apt-get update fail?")
        merged: dict[str, str] = {}
        for name in files:
            text = self.runner.run(["/usr/lib/apt/apt-helper", "cat-file", name]).stdout
            for pkg, ver in parse_packages(text).items():
                if pkg not in merged or versions.compare(ver, merged[pkg]) > 0:
                    merged[pkg] = ver
        return merged

    def execute(self, plan: PackagePlan) -> None:
        if plan.install:
            argv = ["apt-get", *LOCK, "install", "-y", "--no-install-recommends", *DPKG_OPTS]
            if plan.downgrade:
                argv.append("--allow-downgrades")
            argv += [f"{n}={v}" for n, v in plan.install]
            self.runner.run(argv, env=APT_ENV)
        if plan.remove:
            self.runner.run(["apt-get", *LOCK, "remove", "-y", *DPKG_OPTS, *plan.remove], env=APT_ENV)

    def release_schema(self, tag: str) -> str:
        """The profile schema of release `tag`, from its arcade-defaults package, without touching the
        cabinet's apt state: a private sources list and lists directory, then `apt-get download`
        (apt checks the repository's signature as for any install) and `dpkg-deb -x`."""
        version = versions.package_version(tag)
        keyring = self.paths.on_device(self.paths.keyring)
        with tempfile.TemporaryDirectory(prefix="arcade-agent-schema.") as tmp:
            base = Path(tmp)
            (base / "lists" / "partial").mkdir(parents=True)
            (base / "parts").mkdir()
            (base / "sources.list").write_text(f"deb [signed-by={keyring}] {release_uri(tag)} ./\n")
            opts = [
                "-o", f"Dir::Etc::SourceList={base / 'sources.list'}",
                "-o", f"Dir::Etc::SourceParts={base / 'parts'}",
                "-o", f"Dir::State::Lists={base / 'lists'}",
                "-o", "Dir::Cache::pkgcache=", "-o", "Dir::Cache::srcpkgcache=",
                "-o", "APT::Sandbox::User=root",
            ]
            self.runner.run(["apt-get", *opts, "update"], env=APT_ENV)
            self.runner.run(["apt-get", *opts, "download", f"arcade-defaults={version}"], cwd=tmp, env=APT_ENV)
            debs = sorted(base.glob("arcade-defaults_*.deb"))
            if not debs:
                raise PlanError(f"apt-get download left no arcade-defaults .deb for {tag}")
            self.runner.run(["dpkg-deb", "-x", str(debs[0]), str(base / "x")])
            schema = base / "x" / "usr" / "share" / "arcade" / "profile.schema.json"
            try:
                return schema.read_text(encoding="utf-8")
            except FileNotFoundError:
                raise PlanError(f"arcade-defaults {version} ships no profile.schema.json") from None
