import ast
import json
import unittest

from arcade_agent import profile
from arcade_agent.schema import SUBSET, SchemaError, Validator
from tests.helpers import REPO

SCHEMA = REPO / "schema" / "profile.schema.json"


class BundledSchema(unittest.TestCase):
    def test_bundled_copy_equals_the_contract(self):
        # The agent validates first-boot profiles with its own copy (docs/agent.md#which-schema-checks-a-profile);
        # it must be byte-for-byte schema/profile.schema.json.
        self.assertEqual(profile.bundled_schema_text(), SCHEMA.read_text(encoding="utf-8"),
                         "copy schema/profile.schema.json to agent/arcade_agent/data/profile.schema.json")

    def test_subset_matches_the_repository_check(self):
        source = (REPO / "scripts" / "check-schema.py").read_text()
        start = source.index("SUBSET = {")
        names = ast.literal_eval(source[start + len("SUBSET = "):source.index("}", start) + 1])
        self.assertEqual(SUBSET, names)


class RepositoryProfiles(unittest.TestCase):
    def setUp(self):
        self.v = Validator(json.loads(SCHEMA.read_text()))

    def test_example_and_valid_profiles_pass(self):
        paths = [REPO / "examples" / "profile.example.json", *sorted((REPO / "schema/tests/valid").glob("*.json"))]
        for path in paths:
            with self.subTest(path.name):
                self.assertEqual(self.v.errors(json.loads(path.read_text())), [])

    def test_invalid_profiles_fail(self):
        paths = sorted((REPO / "schema/tests/invalid").glob("*.json"))
        self.assertTrue(paths)
        for path in paths:
            with self.subTest(path.name):
                self.assertNotEqual(self.v.errors(json.loads(path.read_text())), [])


class Keywords(unittest.TestCase):
    def errors(self, schema, instance):
        return Validator(schema).errors(instance)

    def test_ref_siblings_apply_too(self):
        schema = {"$defs": {"base": {"type": "object", "additionalProperties": False,
                                     "properties": {"core": {"type": "string"}}}},
                  "$ref": "#/$defs/base", "properties": {"core": {"enum": ["fbneo"]}}}
        self.assertEqual(self.errors(schema, {"core": "fbneo"}), [])
        self.assertTrue(self.errors(schema, {"core": "snes9x"}))
        self.assertTrue(self.errors(schema, {"other": 1}))

    def test_types(self):
        self.assertTrue(self.errors({"type": "integer"}, True))
        self.assertEqual(self.errors({"type": "integer"}, 3), [])
        self.assertTrue(self.errors({"type": "string"}, 3))
        self.assertEqual(self.errors({"type": ["string", "null"]}, None), [])

    def test_unique_items_uses_json_equality(self):
        self.assertTrue(self.errors({"uniqueItems": True}, [1, 1.0]))
        self.assertEqual(self.errors({"uniqueItems": True}, [1, True]), [])
        self.assertTrue(self.errors({"uniqueItems": True}, [{"a": 1, "b": 2}, {"b": 2, "a": 1}]))

    def test_pattern_is_a_search(self):
        self.assertEqual(self.errors({"pattern": "b"}, "abc"), [])
        self.assertTrue(self.errors({"pattern": "^b"}, "abc"))
        self.assertEqual(self.errors({"pattern": "^b"}, 5), [])  # pattern only constrains strings

    def test_additional_properties_skips_pattern_matches(self):
        schema = {"patternProperties": {"^x-": {"type": "string"}}, "additionalProperties": False}
        self.assertEqual(self.errors(schema, {"x-a": "s"}), [])
        self.assertTrue(self.errors(schema, {"x-a": 1}))
        self.assertTrue(self.errors(schema, {"y": "s"}))

    def test_additional_properties_schema_and_property_names(self):
        schema = {"propertyNames": {"pattern": "^[a-z]+$"}, "additionalProperties": {"type": "integer"}}
        self.assertEqual(self.errors(schema, {"ab": 1}), [])
        self.assertTrue(self.errors(schema, {"AB": 1}))
        self.assertTrue(self.errors(schema, {"ab": "x"}))

    def test_min_items_required_items(self):
        schema = {"type": "object", "required": ["a"],
                  "properties": {"a": {"type": "array", "minItems": 1, "items": {"enum": [1, 2]}}}}
        self.assertTrue(self.errors(schema, {}))
        self.assertTrue(self.errors(schema, {"a": []}))
        self.assertTrue(self.errors(schema, {"a": [3]}))
        self.assertEqual(self.errors(schema, {"a": [2]}), [])

    def test_keyword_outside_the_subset_is_an_error(self):
        with self.assertRaises(SchemaError):
            self.errors({"oneOf": [{"type": "string"}]}, "x")
        with self.assertRaises(SchemaError):
            self.errors({"$ref": "https://example.invalid/s.json"}, "x")
        with self.assertRaises(SchemaError):
            self.errors({"$ref": "#/$defs/missing"}, "x")

    def test_error_paths_are_json_pointers(self):
        schema = {"properties": {"games": {"additionalProperties": False}}}
        self.assertEqual(self.errors(schema, {"games": {"arcade/sf2": 1}}),
                         ["/games/arcade~1sf2: 'arcade/sf2' is not allowed here"])


if __name__ == "__main__":
    unittest.main()
