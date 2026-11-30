import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from search_tools import glob_to_regex
from task_tools import execute


class SearchTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()

    def call(self, name, budget=12000, checkpoint=lambda: None, **args):
        return execute(self.root, "read", name, args, False, None, checkpoint, budget)

    def test_glob_patterns_and_mtime(self):
        for pattern, name, expected in (
            ("**/*.py", "test.py", True), ("**/*.py", "src/test.py", True),
            ("src/**/test_?.[pj]y", "src/a/b/test_x.py", True),
            ("src/*.py", "src/lib/test.py", False), ("*.py", "A.PY", os.name == "nt"),
        ):
            with self.subTest(pattern=pattern, name=name):
                self.assertEqual(bool(glob_to_regex(pattern).fullmatch(name)), expected)
        older = self.root / "older.py"
        older.touch()
        os.utime(older, (1000, 1000))
        (self.root / "newer.py").touch()
        self.assertEqual(self.call("glob", pattern="**/*.py")["files"], ["newer.py", "older.py"])

    def test_grep_context_modes_multiline_and_paging(self):
        (self.root / "a.txt").write_text("before\nAlpha\nafter\nAlpha\n", encoding="utf-8")
        self.assertEqual(self.call("grep", pattern="alpha", case_insensitive=True)["files"], ["a.txt"])
        self.assertEqual(self.call("grep", pattern="Alpha", output_mode="count")["counts"],
                         [{"path": "a.txt", "count": 2}])
        result = self.call("grep", pattern="Alpha.*after", multiline=True, output_mode="content",
                           head_limit=1, context_lines=1)
        self.assertEqual(result["lines"], ["a.txt-1-before"])
        self.assertEqual(result["next_offset"], 1)
        self.assertEqual(self.call("grep", pattern="Alpha", output_mode="content", offset=1)["lines"],
                         ["a.txt:4:Alpha"])
        with self.assertRaisesRegex(ValueError, "Invalid regular expression"):
            self.call("grep", pattern="[")

    def test_excluded_files_binary_and_large(self):
        for name in (".env", ".ssh/config", "secret.pem", "secrets.toml", "build/in.txt",
                     "credentials.json", "ok.txt"):
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("match", encoding="utf-8")
        (self.root / "binary.txt").write_bytes(b"match\0")
        (self.root / "large.txt").write_bytes(b"match" * 110_000)
        self.assertEqual(self.call("glob", pattern="**")["files"], ["ok.txt"])
        self.assertEqual(self.call("grep", pattern="match")["files"], ["ok.txt"])

    def test_external_symlink(self):
        with tempfile.TemporaryDirectory() as other:
            outside = Path(other) / "external.txt"
            outside.write_text("match", encoding="utf-8")
            try:
                (self.root / "link.txt").symlink_to(outside)
            except OSError:
                self.skipTest("This Windows environment does not permit creating symlinks.")
            self.assertEqual(self.call("glob", pattern="**")["files"], [])
            self.assertEqual(self.call("grep", pattern="match")["files"], [])

    def test_read_file_pages_on_line_boundaries(self):
        sample = self.root / "sample.txt"
        sample.write_text("aaaa\nbbbb\n" + "z" * 2500 + "\nend", encoding="utf-8")
        first = self.call("read_file", 9, path="sample.txt")
        self.assertEqual((first["text"], first["next_start_line"], first["total_lines"]), ("1: aaaa", 2, 4))
        second = self.call("read_file", path="sample.txt", start_line=3, limit=1)
        self.assertTrue(second["text"].endswith(" […]"))
        self.assertEqual(second["next_start_line"], 4)
        sample.write_bytes(b"\0")
        with self.assertRaisesRegex(ValueError, "binary"):
            self.call("read_file", path="sample.txt")
        sample.write_bytes(b"\xff")
        with self.assertRaisesRegex(ValueError, "UTF-8"):
            self.call("read_file", path="sample.txt")

    def test_grep_checkpoint_can_cancel(self):
        (self.root / "search.txt").write_text("match", encoding="utf-8")

        def checkpoint():
            raise InterruptedError("Cancelled")

        with self.assertRaises(InterruptedError):
            self.call("grep", pattern="match", checkpoint=checkpoint)

    @unittest.skipUnless(shutil.which("git"), "Git unavailable")
    def test_git_search_and_patch_protection(self):
        def git(*args):
            subprocess.run(["git", "-C", str(self.root), *args], check=True, capture_output=True, timeout=15)

        git("init")
        (self.root / ".gitignore").write_text("ignored.txt\n", encoding="utf-8")
        for name in (".env", "visible.txt", "ignored.txt"):
            (self.root / name).write_text("base", encoding="utf-8")
        git("add", "--", ".env", "visible.txt", ".gitignore")
        git("-c", "user.email=fixture@example.com", "-c", "user.name=Fixture", "commit", "-m", "fixture")
        self.assertNotIn("ignored.txt", self.call("glob", pattern="**")["files"])
        git("config", "core.autocrlf", "true")
        for name in (".env", "visible.txt"):
            (self.root / name).write_text("private" if name == ".env" else "public", encoding="utf-8")
        self.assertEqual(self.call("git_status")["entries"], [{"path": "visible.txt", "status": " M"}])
        diff = self.call("git_diff")["diff"]
        self.assertIn("+public", diff)
        self.assertNotIn("private", diff)
        show = self.call("git_show", ref="HEAD")["diff"]
        self.assertIn("visible.txt", show)
        self.assertNotIn(".env", show)
        self.assertIn("fixture", self.call("git_log")["text"])
        with self.assertRaisesRegex(ValueError, "unsupported"):
            self.call("git_show", ref="--output=test")
