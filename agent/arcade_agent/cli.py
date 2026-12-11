"""arcade-agent run | check-profile | render --dry-run (docs/agent.md#commands)."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from arcade_agent import fetch, files, profile, reconcile
from arcade_agent.paths import Paths
from arcade_agent.system import SubprocessRunner


def _load(source: str | None, paths: Paths) -> dict:
    url = source or fetch.profile_url(paths)
    if "://" not in url:
        url = Path(url).resolve().as_uri()
        return profile.parse(fetch.fetch(url))
    return profile.parse(fetch.fetch(url, paths))


def cmd_run(args: argparse.Namespace) -> int:
    ctx = reconcile.Context(paths=Paths(Path(args.root)), runner=SubprocessRunner(), max_wait=args.max_wait)
    code, result = reconcile.run(ctx)
    # One line on standard output: the journal keeps it, `journalctl -u arcade-agent -o cat` shows it.
    print(json.dumps(result, sort_keys=True, separators=(",", ":")), flush=True)
    return code


def cmd_check(args: argparse.Namespace) -> int:
    paths = Paths(Path(args.root))
    try:
        prof = _load(args.profile, paths)
    except (fetch.FetchError, profile.ProfileError) as error:
        print(f"arcade-agent: {error}", file=sys.stderr)
        return 1
    schema = Path(args.schema).read_text(encoding="utf-8") if args.schema else profile.bundled_schema_text()
    errors = profile.validate(prof, schema)
    for error in errors:
        print(error)
    if not errors:
        print(f"ok: release {prof.get('release')}, systems {', '.join(prof.get('systems', []))}")
    return 1 if errors else 0


def cmd_render(args: argparse.Namespace) -> int:
    if not args.dry_run:
        print("arcade-agent: render only runs with --dry-run; `arcade-agent run` applies", file=sys.stderr)
        return 2
    paths = Paths(Path(args.root))
    try:
        prof = _load(args.profile, paths)
    except (fetch.FetchError, profile.ProfileError) as error:
        print(f"arcade-agent: {error}", file=sys.stderr)
        return 1
    errors = profile.validate(prof, profile.bundled_schema_text())
    if errors:
        for error in errors:
            print(error, file=sys.stderr)
        return 1
    file_plan, rendered = reconcile.dry_render(prof, paths)
    for path in sorted(file_plan.write):
        old = files.read_text(path)
        print(f"=== {'change' if old is not None else 'create'} {paths.on_device(path)}")
        if args.contents:
            print(file_plan.write[path], end="")
    for path in file_plan.remove:
        print(f"=== remove {paths.on_device(path)}")
    for path in file_plan.unchanged:
        print(f"=== unchanged {paths.on_device(path)}")
    for warning in rendered.warnings:
        print(f"warning: {warning}", file=sys.stderr)
    return 0


def parser() -> argparse.ArgumentParser:
    top = argparse.ArgumentParser(prog="arcade-agent", description="Apply this cabinet's profile.")
    top.add_argument("--root", default="/", help=argparse.SUPPRESS)  # a scratch tree, for tests and dry runs
    sub = top.add_subparsers(dest="command", required=True)

    run = sub.add_parser("run", help="converge once: fetch, validate, install, render, mount")
    run.add_argument("--max-wait", type=float, default=3600.0,
                     help="seconds to wait for the cabinet to be idle before giving up (default 3600)")
    run.set_defaults(func=cmd_run)

    check = sub.add_parser("check-profile", help="validate a profile (default: the one arcade.conf names)")
    check.add_argument("profile", nargs="?", help="a path or an http(s)/file URL")
    check.add_argument("--schema", help="a schema file instead of the bundled copy")
    check.set_defaults(func=cmd_check)

    rnd = sub.add_parser("render", help="show the files a profile renders to")
    rnd.add_argument("--dry-run", action="store_true", help="write nothing (required)")
    rnd.add_argument("--profile", help="a path or URL (default: the one arcade.conf names)")
    rnd.add_argument("--contents", action="store_true", help="print each file's new contents")
    rnd.set_defaults(func=cmd_render)
    return top


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    return args.func(args)
