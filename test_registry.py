import unittest
from pathlib import Path

from google.genai import types

from task_tools import schemas, validate
from tool_registry import Param


class RegistryTests(unittest.TestCase):
    def test_integer_coercion_and_rejection(self):
        root = Path.cwd().resolve()
        for value in (5, "5", 5.0):
            with self.subTest(value=value):
                self.assertEqual(validate(root, "read", "read_file",
                                          {"path": "example", "start_line": value})["start_line"], 5)
        for value in (True, 0, -1, 1.5, "abc", "5\x00"):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "start_line"):
                validate(root, "read", "read_file", {"path": "example", "start_line": value})

    def test_nested_defaults_types_enum_and_bounds(self):
        spec = Param("array", "Items", minimum=1, maximum=2, items=Param("object", "Item", items={
            "status": Param("string", "Status", enum=("ready", "done"), max_length=5),
            "active": Param("boolean", "Active", required=False, default=False),
        }))
        self.assertEqual(spec.normalize("items", [{"status": "ready", "active": "true"}, {"status": "done"}]),
                         [{"status": "ready", "active": True}, {"status": "done", "active": False}])
        for value in ([], [{"status": "other"}], [{"status": "ready", "bad": 1}],
                      [{"status": "ready", "active": 1}], [{"status": "done\x00"}]):
            with self.subTest(value=value), self.assertRaises(ValueError):
                spec.normalize("items", value)

    def test_provider_schemas_and_legacy_calls(self):
        for tool in schemas("edit"):
            types.FunctionDeclaration(name=tool["name"], parameters_json_schema=tool["parameters"])
        root = Path.cwd().resolve()
        args = {"path": "example", "revision": "new", "old_text": "", "new_text": "data"}
        for key in ("args", "arguments"):
            action = {"name": "edit_file", key: args}
            self.assertEqual(validate(root, "edit", action["name"], action.get("args", action.get("arguments"))),
                             {**args, "replace_all": False})
        with self.assertRaisesRegex(ValueError, "unknown"):
            validate(root, "read", "read_file", {"path": "example", "extra": 1})
        with self.assertRaisesRegex(ValueError, "unavailable"):
            validate(root, "read", "run_command", {"command": "test"})
