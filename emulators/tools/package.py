#!/usr/bin/env python3
"""Build one emulator package from a stage (capture.py's output) and a debian/ template.

The template folder (emulators/debian for a module, emulators/common/debian for
arcade-retropie-common) is copied into a fresh build tree beside the stage; every `*.in` file in
it has its @FIELD@ placeholders filled and loses the suffix; debian/changelog is written with the
version. Then `dpkg-buildpackage -b` runs debhelper, whose dh_shlibdeps computes the package's
library dependencies (docs/emulators.md#what-a-package-holds).

    package.py --stage DIR --template DIR --out DIR --package P --version V --module M
               [--depends "a, b"] [--summary S] [--licence L] [--source URL] [--extra FILE]...
               [--arch any|all] [--date RFC2822] [--no-build]

Standard library only; building needs dpkg-dev and debhelper.
"""

from __future__ import annotations

import argparse
import email.utils
import re
import shutil
import subprocess
import sys
import textwrap
from pathlib import Path

PLACEHOLDER = re.compile(r"@([A-Z]+)@")
HOMEPAGE = "https://github.com/mcurcio/arcade"


def long_description(text: str) -> str:
    """A control file's extended description: each line indented, empty lines as ` .`."""
    lines = []
    for paragraph in text.strip().split("\n\n"):
        if lines:
            lines.append(" .")
        lines += [" " + line for line in textwrap.wrap(" ".join(paragraph.split()), 76)]
    return "\n".join(lines)


def fill(text: str, fields: dict[str, str]) -> str:
    def value(match: re.Match) -> str:
        if match.group(1) not in fields:
            raise KeyError(f"no value for @{match.group(1)}@")
        return fields[match.group(1)]
    return PLACEHOLDER.sub(value, text)


def changelog(package: str, version: str, date: str, summary: str) -> str:
    return (f"{package} ({version}) trixie; urgency=medium\n\n"
            f"  * {summary}\n\n"
            f" -- arcade <noreply@example.invalid>  {date}\n")


def prepare(args: argparse.Namespace) -> Path:
    tree = args.work / args.package
    if tree.exists():
        shutil.rmtree(tree)
    shutil.copytree(args.template, tree / "debian", symlinks=True)
    shutil.copytree(args.stage, tree / "stage", symlinks=True)
    for extra in args.extra:
        shutil.copy2(extra, tree / extra.name)

    sources = (args.stage / "sources.txt").read_text().splitlines()
    sources = [f"{args.source} {args.commit}"] + sources if args.commit else sources
    (tree / "stage" / "sources.txt").write_text("".join(f"{line}\n" for line in sources))
    fields = {
        "PACKAGE": args.package,
        "ARCH": args.arch,
        "DEPENDS": args.depends or "",
        "SUMMARY": args.summary,
        "LONG": long_description(args.long or args.summary),
        "HOMEPAGE": HOMEPAGE,
        "MODULE": args.module,
        "SOURCE": args.source or "RetroPie-Setup",
        "LICENCE": args.licence or "see the upstream source",
        "SOURCES": "\n".join(f" {line}" for line in sources) or " (none)",
    }
    for template in sorted((tree / "debian").rglob("*.in")):
        template.with_suffix("").write_text(fill(template.read_text(), fields))
        template.unlink()
    control = (tree / "debian" / "control").read_text()
    (tree / "debian" / "control").write_text(re.sub(r", \n", "\n", control))  # no extra depends
    (tree / "debian" / "changelog").write_text(changelog(args.package, args.version, args.date,
                                                         f"Built from RetroPie-Setup's {args.module} module."))
    return tree


def build(tree: Path, out: Path) -> list[Path]:
    subprocess.run(["dpkg-buildpackage", "-b", "-us", "-uc"], cwd=tree, check=True)
    out.mkdir(parents=True, exist_ok=True)
    debs = []
    for deb in sorted(tree.parent.glob("*.deb")):
        target = out / deb.name
        shutil.move(deb, target)
        debs.append(target)
    if not debs:
        raise SystemExit("package.py: dpkg-buildpackage made no .deb")
    return debs


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--stage", type=Path, required=True)
    parser.add_argument("--template", type=Path, required=True)
    parser.add_argument("--work", type=Path, required=True, help="a scratch folder for the build tree")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--package", required=True)
    parser.add_argument("--version", required=True)
    parser.add_argument("--module", required=True)
    parser.add_argument("--arch", default="any", choices=["any", "all"])
    parser.add_argument("--depends", default="")
    parser.add_argument("--summary", required=True)
    parser.add_argument("--long", default="")
    parser.add_argument("--licence", default="")
    parser.add_argument("--source", default="")
    parser.add_argument("--commit", default="")
    parser.add_argument("--extra", type=Path, action="append", default=[], help="a file copied beside debian/")
    parser.add_argument("--date", default=email.utils.formatdate(localtime=False))
    parser.add_argument("--no-build", action="store_true", help="prepare the build tree only")
    args = parser.parse_args(argv)

    tree = prepare(args)
    if args.no_build:
        print(tree)
        return 0
    for deb in build(tree, args.out):
        print(deb)
    return 0


if __name__ == "__main__":
    sys.exit(main())
