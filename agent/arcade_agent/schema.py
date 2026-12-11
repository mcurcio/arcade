"""A JSON Schema validator for exactly the keyword subset of docs/profile.md#the-schema-subset.

The agent cannot install jsonschema (the base image holds Debian's python3 only), and the schema
promises to stay inside this subset (scripts/check-schema.py enforces it). A keyword outside the
subset is an error here, not silently ignored, so a schema that drifts fails loudly.
"""

from __future__ import annotations

import json
import re
from functools import lru_cache
from typing import Any

# Keep in step with docs/profile.md#the-schema-subset.
ANNOTATIONS = {"$schema", "$id", "$defs", "title", "description"}
ASSERTIONS = {
    "$ref", "type", "enum", "pattern", "minItems", "uniqueItems", "items",
    "properties", "required", "additionalProperties", "patternProperties", "propertyNames",
}
SUBSET = ANNOTATIONS | ASSERTIONS


class SchemaError(Exception):
    """The schema itself uses something outside the subset or a reference that does not resolve."""


@lru_cache(maxsize=256)
def _regex(pattern: str) -> re.Pattern[str]:
    return re.compile(pattern)


def _json_type_ok(instance: Any, name: str) -> bool:
    if name == "object":
        return isinstance(instance, dict)
    if name == "array":
        return isinstance(instance, list)
    if name == "string":
        return isinstance(instance, str)
    if name == "boolean":
        return isinstance(instance, bool)
    if name == "null":
        return instance is None
    if name == "integer":
        return (isinstance(instance, int) and not isinstance(instance, bool)) or (
            isinstance(instance, float) and instance.is_integer()
        )
    if name == "number":
        return isinstance(instance, (int, float)) and not isinstance(instance, bool)
    raise SchemaError(f"unknown type {name!r}")


def _canonical(value: Any) -> str:
    """JSON equality as the spec means it: 1 equals 1.0, true does not equal 1, key order is ignored."""

    def norm(v: Any) -> Any:
        if isinstance(v, bool) or v is None or isinstance(v, str):
            return v
        if isinstance(v, (int, float)):
            return float(v)
        if isinstance(v, list):
            return [norm(x) for x in v]
        if isinstance(v, dict):
            return {k: norm(x) for k, x in v.items()}
        return v

    return json.dumps([type(value) is bool, norm(value)], sort_keys=True)


class Validator:
    def __init__(self, schema: dict[str, Any]):
        if not isinstance(schema, dict):
            raise SchemaError("the schema is not an object")
        self.schema = schema

    def _resolve(self, ref: str) -> Any:
        if not ref.startswith("#/$defs/"):
            raise SchemaError(f"$ref {ref!r}: only local #/$defs/<name> references are in the subset")
        name = ref[len("#/$defs/"):]
        try:
            return self.schema["$defs"][name]
        except (KeyError, TypeError):
            raise SchemaError(f"$ref {ref!r} does not resolve") from None

    def errors(self, instance: Any) -> list[str]:
        """Every violation as "<JSON pointer>: <message>", empty when the instance is valid."""
        found: list[str] = []
        self._check(instance, self.schema, "", found, depth=0)
        return found

    def is_valid(self, instance: Any) -> bool:
        return not self.errors(instance)

    def _check(self, inst: Any, schema: Any, where: str, out: list[str], depth: int) -> None:
        if depth > 64:
            raise SchemaError("$ref chain too deep (a reference cycle?)")
        if schema is True:
            return
        if schema is False:
            out.append(f"{where or '/'}: not allowed")
            return
        if not isinstance(schema, dict):
            raise SchemaError(f"subschema at {where or '/'} is not an object or boolean")
        unknown = set(schema) - SUBSET
        if unknown:
            raise SchemaError(f"keywords outside the subset: {sorted(unknown)}")
        at = where or "/"

        if "$ref" in schema:
            # Sibling keywords apply as well as the referenced schema (2020-12 semantics).
            self._check(inst, self._resolve(schema["$ref"]), where, out, depth + 1)

        if "type" in schema:
            types = schema["type"] if isinstance(schema["type"], list) else [schema["type"]]
            if not any(_json_type_ok(inst, t) for t in types):
                out.append(f"{at}: expected {' or '.join(types)}")
                return  # the rest would only repeat the type error

        if "enum" in schema:
            allowed = {_canonical(v) for v in schema["enum"]}
            if _canonical(inst) not in allowed:
                out.append(f"{at}: {json.dumps(inst)} is not one of {json.dumps(schema['enum'])}")

        if isinstance(inst, str) and "pattern" in schema:
            if not _regex(schema["pattern"]).search(inst):
                out.append(f"{at}: {json.dumps(inst)} does not match {schema['pattern']}")

        if isinstance(inst, list):
            if "minItems" in schema and len(inst) < schema["minItems"]:
                out.append(f"{at}: needs at least {schema['minItems']} item(s)")
            if schema.get("uniqueItems"):
                seen: set[str] = set()
                for item in inst:
                    key = _canonical(item)
                    if key in seen:
                        out.append(f"{at}: {json.dumps(item)} appears more than once")
                    seen.add(key)
            if "items" in schema:
                for i, item in enumerate(inst):
                    self._check(item, schema["items"], f"{where}/{i}", out, depth + 1)

        if isinstance(inst, dict):
            for name in schema.get("required", []):
                if name not in inst:
                    out.append(f"{at}: {name!r} is required")
            props = schema.get("properties", {})
            pattern_props = schema.get("patternProperties", {})
            for key, value in inst.items():
                child = f"{where}/{_escape(key)}"
                if "propertyNames" in schema:
                    self._check(key, schema["propertyNames"], child, out, depth + 1)
                matched = False
                if key in props:
                    matched = True
                    self._check(value, props[key], child, out, depth + 1)
                for pattern, sub in pattern_props.items():
                    if _regex(pattern).search(key):
                        matched = True
                        self._check(value, sub, child, out, depth + 1)
                if not matched and "additionalProperties" in schema:
                    extra = schema["additionalProperties"]
                    if extra is False:
                        out.append(f"{child}: {key!r} is not allowed here")
                    else:
                        self._check(value, extra, child, out, depth + 1)


def _escape(key: str) -> str:
    return key.replace("~", "~0").replace("/", "~1")
