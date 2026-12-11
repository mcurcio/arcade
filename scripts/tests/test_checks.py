"""Tests for the repository-wide check scripts (standard library only)."""

from __future__ import annotations

import importlib.util
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent


def load(name: str):
    spec = importlib.util.spec_from_file_location(name.replace("-", "_"), SCRIPTS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


check_schema = load("check-schema")
check_links = load("check-links")


class SubsetTest(unittest.TestCase):
    def test_allowed_keywords_pass(self) -> None:
        schema = {"type": "object", "properties": {"oneOf": {"type": "string"}}, "additionalProperties": False}
        self.assertEqual(check_schema.subset_violations(schema), [])

    def test_keyword_outside_subset_is_named_with_its_path(self) -> None:
        schema = {"$defs": {"x": {"oneOf": [{"type": "string"}]}}}
        self.assertEqual(check_schema.subset_violations(schema), ["#/$defs/x/oneOf: keyword outside the subset"])

    def test_nested_in_additional_properties_is_checked(self) -> None:
        schema = {"additionalProperties": {"minLength": 1}}
        self.assertEqual(len(check_schema.subset_violations(schema)), 1)

    def test_shipped_schema_is_inside_the_subset(self) -> None:
        import json

        schema = json.loads((SCRIPTS.parent / "schema" / "profile.schema.json").read_text())
        self.assertEqual(check_schema.subset_violations(schema), [])


class SlugTest(unittest.TestCase):
    def test_github_style_slugs(self) -> None:
        self.assertEqual(check_links.slug("The schema subset"), "the-schema-subset")
        self.assertEqual(check_links.slug("Boot and converge"), "boot-and-converge")
        self.assertEqual(check_links.slug("0001: The `arcade` architecture"), "0001-the-arcade-architecture")


if __name__ == "__main__":
    unittest.main()
