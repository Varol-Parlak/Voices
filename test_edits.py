import json
import tempfile
import time
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

from edit_tools import apply_edit
from providers import ModelTurn
from task_tools import digest, execute, restore_file, schemas, undo_path, validate
from tasks import Tasks
from verification import verification_command


class EditTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.path = self.root / "sample.txt"
        self.path.write_bytes(b"alpha\r\nbeta\r\n")
        self.reads = {}

    def call(self, name, approved=False, **args):
        return execute(self.root, "edit", name, args, approved, lambda *_: None, lambda: None,
                       12000, reads=self.reads)

    def test_patch_uses_existing_revision_checks_and_keeps_original_line_endings(self):
        patch = "diff --git a/sample.txt b/sample.txt\n--- a/sample.txt\n+++ b/sample.txt\n@@ -1,2 +1,2 @@\n alpha\n-beta\n+new\n"
        with self.assertRaisesRegex(ValueError, "Read the file first"):
            self.call("apply_patch", path="sample.txt", patch=patch)
        self.call("read_file", path="sample.txt")
        with self.assertRaisesRegex(ValueError, "context differs"):
            self.call("apply_patch", path="sample.txt", patch=patch.replace("-beta", "-stale"))
        with self.assertRaisesRegex(ValueError, "headers must name"):
            self.call("apply_patch", path="sample.txt", patch=patch.replace("+++ b/sample.txt", "+++ b/other"))
        self.assertEqual(self.path.read_bytes(), b"alpha\r\nbeta\r\n")
        outcome = self.call("apply_patch", path="sample.txt", patch=patch)
        self.assertIn("+new", outcome["diff"])
        self.assertEqual(self.path.read_bytes(), b"alpha\r\nnew\r\n")
        self.assertNotIn("apply_patch", {tool["name"] for tool in schemas("read")})

    def test_diagnostics_and_json_argument_repair(self):
        broken = self.call("write_file", path="sample.py", content="def bad(\n")
        self.assertEqual(broken["diagnostics"][0]["line"], 1)
        fixed = self.call("write_file", path="sample.py", content="def good():\n    return 1\n")
        self.assertNotIn("diagnostics", fixed)
        self.assertEqual(validate(self.root, "read", "read_file", '{"path": "sample.py"}')["path"], "sample.py")
        with self.assertRaisesRegex(ValueError, "Malformed JSON at line 1, column"):
            validate(self.root, "read", "read_file", '{"path": }')
        with self.assertRaisesRegex(ValueError, "Missing required argument"):
            validate(self.root, "read", "read_file", "{}")

    def test_detected_verification_prefers_explicit_project_configuration(self):
        (self.root / "package.json").write_text(
            '{"scripts":{"test":"echo no test specified","lint":"example-linter"}}', encoding="utf-8"
        )
        self.assertEqual(verification_command(self.root), "npm run lint")
        settings = self.root / ".voices"
        settings.mkdir()
        (settings / "verify.txt").write_text("python -m unittest\n", encoding="utf-8")
        self.assertEqual(verification_command(self.root), "python -m unittest")
        (settings / "verify.txt").write_text("one\ntwo\n", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "single line"):
            verification_command(self.root)

    def test_matching_tiers_and_newlines(self):
        for original, old, new, expected, tier in (
            ("alpha\r\nbeta\r\n", "alpha\nbeta", "one\ntwo", "one\r\ntwo\r\n", "exact"),
            ("alpha    \nbeta", "alpha\nbeta", "one\ntwo", "one\ntwo", "trailing_whitespace"),
            ("  a\r\n    b\r\n", "a\n  b", "z\n  y", "  z\r\n    y\r\n", "indentation"),
            ("a\r\nb\nc\r\n", "b\nc", "x\ny", "a\r\nx\r\ny\r\n", "exact"),
        ):
            with self.subTest(tier=tier, original=original):
                self.assertEqual(apply_edit(original, old, new), (expected, tier, 1))

    def test_errors_and_replace_all(self):
        with self.assertRaisesRegex(ValueError, "lines 1, 3"):
            apply_edit("alpha\nbeta\nalpha", "alpha", "changed")
        with self.assertRaisesRegex(ValueError, r"(?s)Closest match:.*1: alpha"):
            apply_edit("alpha\nbeta", "alfa", "changed")
        self.assertEqual(apply_edit("alpha\nalpha", "alpha", "z", replace_all=True), ("z\nz", "exact", 2))

    def test_read_required_stale_and_legacy_revision(self):
        edit = {"path": "sample.txt", "old_text": "alpha", "new_text": "changed"}
        with self.assertRaisesRegex(ValueError, "Read the file first"):
            self.call("edit_file", **edit, revision=digest(self.path.read_bytes()))
        initial = self.call("read_file", path="sample.txt", limit=1)
        self.path.write_bytes(b"external")
        with self.assertRaisesRegex(ValueError, "changed since"):
            self.call("edit_file", **edit)
        self.path.write_bytes(b"alpha\r\nbeta\r\n")
        result = self.call("edit_file", **edit, revision=initial["revision"])
        self.assertIn("+changed", result["diff"])
        self.assertNotIn("revision", next(item for item in schemas("edit") if item["name"] == "edit_file")
                         ["parameters"]["properties"])

    def test_multi_edit_one_write_and_undo(self):
        self.call("read_file", path="sample.txt")
        with self.assertRaisesRegex(ValueError, "Edit 2 failed"):
            self.call("multi_edit", path="sample.txt", edits=[
                {"old_text": "alpha", "new_text": "changed"},
                {"old_text": "missing", "new_text": "wrong"},
            ])
        self.assertEqual(self.path.read_bytes(), b"alpha\r\nbeta\r\n")
        result = self.call("multi_edit", path="sample.txt", edits=[
            {"old_text": "alpha", "new_text": "changed"}, {"old_text": "changed", "new_text": "done"},
        ])
        self.assertEqual(self.path.read_bytes(), b"done\r\nbeta\r\n")
        record = result["_undo"]
        restore_file(undo_path(self.root, "sample.txt", record), record)
        self.assertEqual(self.path.read_bytes(), b"alpha\r\nbeta\r\n")

    def test_write_and_delete_undo_and_protection(self):
        with self.assertRaisesRegex(ValueError, "Read the file first"):
            self.call("write_file", path="sample.txt", content="changed")
        self.call("read_file", path="sample.txt")
        overwrite = self.call("write_file", path="sample.txt", content="changed")["_undo"]
        restore_file(undo_path(self.root, "sample.txt", overwrite), overwrite)
        self.assertEqual(self.path.read_bytes(), b"alpha\r\nbeta\r\n")
        created = self.call("write_file", path="src/lib/file.txt", content="new")["_undo"]
        restore_file(undo_path(self.root, "src/lib/file.txt", created), created)
        self.assertFalse((self.root / "src/lib/file.txt").exists())
        for path in (".env", "../escape.txt", "build/file.txt"):
            with self.subTest(path=path), self.assertRaises(ValueError):
                self.call("write_file", path=path, content="private")
        with self.assertRaisesRegex(ValueError, "changed since"):
            self.call("delete_file", approved=True, path="sample.txt")
        self.reads.clear()
        with self.assertRaisesRegex(ValueError, "approval"):
            self.call("delete_file", path="sample.txt")
        deleted = self.call("delete_file", path="sample.txt", approved=True)["_undo"]
        self.assertFalse(self.path.exists())
        restore_file(undo_path(self.root, "sample.txt", deleted), deleted)
        self.assertTrue(self.path.exists())

    def test_write_rejects_symlink_even_inside_project(self):
        try:
            (self.root / "link.txt").symlink_to(self.path)
        except OSError:
            self.skipTest("This Windows environment does not permit creating symlinks.")
        self.call("read_file", path="sample.txt")
        with self.assertRaisesRegex(ValueError, "symlink"):
            self.call("write_file", path="link.txt", content="changed")

    def test_same_turn_edits_and_legacy_pending_action(self):
        store = Tasks(self.root / "tasks.sqlite3")
        config = {"project": str(self.root), "provider": "ollama", "model": "model", "mode": "edit",
                  "prompt": "test", "system": ""}
        read = {"name": "read_file", "args": {"path": "sample.txt"}}
        first = {"name": "edit_file", "args": {"path": "sample.txt", "old_text": "alpha", "new_text": "step"}}
        second = {"name": "edit_file", "args": {"path": "sample.txt", "old_text": "step", "new_text": "done"}}
        turn = ModelTurn({"role": "assistant", "tool_calls": [{"function": call} for call in (read, first, second)]},
                         [read, first, second])
        answer = ModelTurn({"role": "assistant", "content": "Done"}, [])
        task = str(uuid.uuid4())
        with patch("tasks.request_turn", side_effect=[turn, answer]):
            store.create(task, task, config)
            self.wait(store, task)
        self.assertEqual(self.path.read_bytes(), b"done\r\nbeta\r\n")
        self.assertEqual(store.undo(task)["restored"], ["sample.txt"])
        self.assertEqual(self.path.read_bytes(), b"alpha\r\nbeta\r\n")

        old = {"name": "edit_file", "arguments": {**first["args"], "revision": digest(self.path.read_bytes())}}
        task = str(uuid.uuid4())
        with patch.object(store, "_launch"):
            store.create(task, task, config)
        with store.transaction() as db:
            data = json.loads(store._row(db, task)["data"])
            data.pop("reads")
            data["messages"].append({"role": "assistant", "tool_calls": [{"function": old}]})
            data["pending"] = [{"id": "previous", "call": old, "directory": str(self.root)}]
            store._save(db, task, data)
            store._status(db, task, "interrupted")
        with patch("tasks.request_turn", return_value=answer):
            store.resume(task)
            self.wait(store, task)
        self.assertEqual(self.path.read_bytes(), b"step\r\nbeta\r\n")

    def wait(self, store, task):
        end = time.monotonic() + 4
        while time.monotonic() < end:
            if store.get(task)["status"] == "completed":
                return
            time.sleep(0.02)
        self.fail(store.events(task, 0))
