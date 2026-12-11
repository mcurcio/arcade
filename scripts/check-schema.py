#!/usr/bin/env python3
"""Check the profile schema and every profile the repository ships.

1. schema/profile.schema.json is a valid JSON Schema 2020-12 document.
2. It uses only the keyword subset docs/profile.md#the-schema-subset lists, so
   arcade-agent's standard-library validator can check profiles with it.
3. examples/*.json and schema/tests/valid/*.json validate.
4. Every schema/tests/invalid/*.json is rejected.

Needs the pinned jsonschema (scripts/requirements-checks.txt). Exit 0 when all hold.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCHEMA = ROOT / "schema" / "profile.schema.json"

# Keep in step with docs/profile.md#the-schema-subset.
SUBSET = {
    "$schema", "$id", "$ref", "$defs", "title", "description",
    "type", "enum", "pattern", "minItems", "uniqueItems", "items",
    "properties", "required", "additionalProperties", "patternProperties", "propertyNames",
}
# Keywords whose value maps names to subschemas (the names are not keywords).
NAME_MAPS = {"properties", "patternProperties", "$defs"}


def subset_violations(node: object, path: str = "#") -> list[str]:
    found: list[str] = []
    if not isinstance(node, dict):
        return found
    for key, value in node.items():
        here = f"{path}/{key}"
        if key not in SUBSET:
            found.append(f"{here}: keyword outside the subset")
            continue
        if key in NAME_MAPS:
            for name, sub in value.items():
                found += subset_violations(sub, f"{here}/{name}")
        elif key in {"items", "additionalProperties", "propertyNames"}:
            found += subset_violations(value, here)
    return found


def main() -> int:
    try:
        from jsonschema import Draft202012Validator
    except ImportError:
        print("check-schema: jsonschema is not installed: pip install -r scripts/requirements-checks.txt")
        return 2

    failures: list[str] = []
    schema = json.loads(SCHEMA.read_text())
    try:
        Draft202012Validator.check_schema(schema)
    except Exception as error:  # noqa: BLE001 - report any schema error and stop
        print(f"FAIL {SCHEMA.relative_to(ROOT)}: not a valid 2020-12 schema: {error}")
        return 1
    failures += [f"{SCHEMA.relative_to(ROOT)} {v}" for v in subset_violations(schema)]

    validator = Draft202012Validator(schema)
    should_pass = sorted((ROOT / "examples").glob("*.json")) + sorted((ROOT / "schema/tests/valid").glob("*.json"))
    should_fail = sorted((ROOT / "schema/tests/invalid").glob("*.json"))
    if not should_pass or not should_fail:
        failures.append("no example or test profiles found")

    for path in should_pass:
        errors = list(validator.iter_errors(json.loads(path.read_text())))
        for error in errors:
            failures.append(f"{path.relative_to(ROOT)}: {error.json_path}: {error.message}")
        if not errors:
            print(f"ok   {path.relative_to(ROOT)} validates")
    for path in should_fail:
        if validator.is_valid(json.loads(path.read_text())):
            failures.append(f"{path.relative_to(ROOT)}: validates but must be rejected")
        else:
            print(f"ok   {path.relative_to(ROOT)} is rejected")

    for failure in failures:
        print(f"FAIL {failure}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
