#!/usr/bin/env python3
"""A stand-in for `gh api` that keeps GitHub's releases in a JSON file, for publish-prerelease.sh's tests.

State file ($FAKE_GH_STATE): {"releases": [...], "tags": [...], "calls": [...], "next_id": N,
"rename": {"asset name": "name GitHub gives it"}}. Only the endpoints publish-prerelease.sh uses are
served; anything else fails loudly. --jq runs through the real jq, as gh's does.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path


def main(argv: list[str]) -> int:
    state_path = Path(os.environ["FAKE_GH_STATE"])
    state = json.loads(state_path.read_text())
    if not argv or argv[0] != "api":
        print(f"fake gh: only `gh api` is served, got {argv}", file=sys.stderr)
        return 2
    args = argv[1:]
    method, jq, input_file, endpoint = "GET", None, None, None
    fields: dict[str, object] = {}
    i = 0
    while i < len(args):
        a = args[i]
        if a == "--method":
            method, i = args[i + 1], i + 2
        elif a == "--jq":
            jq, i = args[i + 1], i + 2
        elif a == "--input":
            input_file, i = args[i + 1], i + 2
        elif a == "-H":
            i += 2
        elif a == "--paginate":
            i += 1
        elif a in ("-f", "-F"):
            key, _, value = args[i + 1].partition("=")
            fields[key] = {"true": True, "false": False}.get(value, value) if a == "-F" else value
            i += 2
        else:
            endpoint, i = a, i + 1
    assert endpoint is not None
    state["calls"].append([method, endpoint])
    status, body = serve(state, method, endpoint, fields, input_file)
    state_path.write_text(json.dumps(state))
    if status >= 400:
        print(f"gh: {body.get('message', 'error')} (HTTP {status})", file=sys.stderr)
        return 1
    text = json.dumps(body)
    if jq is not None:
        text = subprocess.run(["jq", "-r", jq], input=text, capture_output=True, text=True, check=True).stdout
        sys.stdout.write(text)
    else:
        print(text)
    return 0


def serve(state: dict, method: str, endpoint: str, fields: dict, input_file: str | None) -> tuple[int, dict]:
    path = endpoint.split("://", 1)[-1]
    path = path.split("/", 1)[1] if "://" in endpoint else path
    path, _, query = path.partition("?")
    releases = state["releases"]
    if m := re.fullmatch(r"repos/[^/]+/[^/]+/releases", path):
        if method == "GET":
            return 200, releases
        release = {
            "id": state["next_id"],
            "tag_name": fields["tag_name"],
            "target_commitish": fields["target_commitish"],
            "draft": fields["draft"],
            "prerelease": fields["prerelease"],
            "assets": [],
            "upload_url": f"https://uploads.github.com/repos/o/r/releases/{state['next_id']}/assets{{?name,label}}",
            "html_url": f"https://github.com/o/r/releases/tag/{fields['tag_name']}",
        }
        state["next_id"] += 1
        releases.append(release)
        return 201, release
    if m := re.fullmatch(r"repos/[^/]+/[^/]+/releases/(\d+)/assets", path):
        release = next(r for r in releases if r["id"] == int(m[1]))
        name = query.removeprefix("name=")
        assert input_file and Path(input_file).is_file(), input_file
        given = state.get("rename", {}).get(name, name)
        release["assets"].append({"name": given, "size": Path(input_file).stat().st_size})
        return 201, {"name": given}
    if m := re.fullmatch(r"repos/[^/]+/[^/]+/releases/(\d+)", path):
        release = next((r for r in releases if r["id"] == int(m[1])), None)
        if release is None:
            return 404, {"message": "Not Found"}
        if method == "DELETE":
            releases.remove(release)
            return 204, {}
        if method == "PATCH":
            release["draft"] = fields.get("draft", release["draft"])
            if not release["draft"] and release["tag_name"] not in state["tags"]:
                state["tags"].append(release["tag_name"])
            return 200, release
    if m := re.fullmatch(r"repos/[^/]+/[^/]+/git/refs/tags/(.+)", path):
        if method == "DELETE":
            if m[1] not in state["tags"]:
                return 422, {"message": "Reference does not exist"}
            state["tags"].remove(m[1])
            return 204, {}
    return 500, {"message": f"fake gh does not serve {method} {endpoint}"}


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
