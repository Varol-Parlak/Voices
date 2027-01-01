import json
import os
import shutil
import subprocess
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import MagicMock, patch

from watchdog.events import FileModifiedEvent

from context import (
    ProjectFileHandler, chunk_non_python_file, chunk_python_file, get_relevant_chunks,
    index_single_file, sync_all_goals,
)
from project_paths import APP_DATA
from server import create_app
from test_support import web_client
from task_tools import execute


class ProjectTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()

    def write(self, name, content):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        return path

    def tool(self, name, *, root=None, mode="read", **args):
        return execute(root or self.root, mode, name, args, False, None, lambda: None, 12000)

    def git(self, *args):
        return subprocess.run(["git", "-C", str(self.root), *args], check=True, capture_output=True, timeout=15)

    def test_index_excerpts_reproduce_their_source_lines(self):
        python = self.write("source.py", "\n\n@cached\ndef first():\n    return 1\n\n\nDEFAULT = 2\n")
        self.assertEqual(chunk_python_file(python), [
            ("@cached\ndef first():\n    return 1", 3, 5), ("DEFAULT = 2", 8, 8),
        ])
        source = "\n\n" + "  value\n" * 48 + "\n"
        for name, chunk in (("broken.py", chunk_python_file), ("notes.md", chunk_non_python_file)):
            lines = source.splitlines()
            excerpts = chunk(self.write(name, source))
            self.assertGreater(len(excerpts), 1)
            for text, first, last in excerpts:
                self.assertEqual(text, "\n".join(lines[first - 1:last]))
            self.assertEqual(sum(last - first + 1 for _, first, last in excerpts), 48)

    def test_watcher_notices_environment_templates_and_skips_unindexed_files(self):
        changed = MagicMock()
        handler = ProjectFileHandler(self.root, changed)
        with patch("context.ProjectPaths") as paths:
            handler.on_any_event(FileModifiedEvent(str(self.root / "noise.bin")))
            paths.assert_not_called()
        handler.on_any_event(FileModifiedEvent(str(self.write(".env.example", "PORT=5500"))))
        changed.set.assert_called_once_with()

    @unittest.skipUnless(shutil.which("git"), "Git unavailable")
    def test_same_visibility_for_file_tools_git_and_old_index(self):
        self.git("init")
        self.write(".gitignore", ".env*\nsrc/ignored/build/\n")
        visible = ["src/core/build/main.py", ".ENV.Example", ".env.sample", ".env.template"]
        hidden = ["build/main.py", "src/ignored/build/main.py", ".env", ".env.example.local",
                  "src/.agents/private.py", "src/credentials.json"]
        for name in visible + hidden:
            self.write(name, "base\n")
        self.git("add", "-f", "--", ".gitignore", *visible, *hidden)
        self.git("-c", "user.email=fixture@example.com", "-c", "user.name=Fixture", "commit", "-m", "fixture")
        for name in visible:
            self.write(name, "fixture_visible\n")
            self.assertIn("fixture_visible", self.tool("read_file", path=name)["text"])
        for name in hidden:
            self.write(name, "fixture_hidden\n")
            with self.assertRaisesRegex(ValueError, "protected"):
                self.tool("read_file", path=name)

        self.assertEqual(set(self.tool("glob", pattern="**")["files"]), {*visible, ".gitignore"})
        self.assertEqual(set(self.tool("grep", pattern="fixture_")["files"]), set(visible))
        self.assertEqual(set(self.tool("list_files", path=".")["entries"]),
                         {".gitignore", "src/", *visible[1:]})
        self.assertEqual({entry["path"] for entry in self.tool("git_status")["entries"]}, set(visible))
        diff = self.tool("git_diff")["diff"]
        self.assertEqual(diff.count("+fixture_visible"), len(visible))
        self.assertNotIn("fixture_hidden", diff)
        self.assertNotIn("diff --git a/src/ignored", self.tool("git_show", ref="HEAD")["diff"])
        nested = self.root / "src"
        self.assertEqual(self.tool("glob", root=nested, pattern="**")["files"], ["core/build/main.py"])
        self.assertIn("+fixture_visible", self.tool("git_diff", root=nested)["diff"])
        self.assertIn("fixture", self.tool("git_log", root=nested)["text"])

        index = MagicMock()
        index.count.return_value = len(visible + hidden)
        index.query.return_value = {
            "documents": [[f"# [{name}]\ncanary {name}" for name in visible + hidden]],
            "distances": [[0.1] * len(visible + hidden)],
            "metadatas": [[{"folder": str(self.root), "file": str(self.root / name)} for name in visible + hidden]],
        }
        with patch("context._get_project_col", return_value=index):
            excerpts = get_relevant_chunks([self.root], "canary", top_k=len(visible))
        self.assertEqual(excerpts.count("canary"), len(visible))
        for name in hidden:
            self.assertNotIn(f"canary {name}\n", excerpts + "\n")

        self.git("add", "-f", "--", ".env")
        self.git("-c", "user.email=fixture@example.com", "-c", "user.name=Fixture", "commit",
                 "-m", "private-only-canary")
        self.assertNotIn("private-only-canary", self.tool("git_log")["text"])

    def test_no_git_nested_source_and_local_registry_guard(self):
        self.write("src/build/main.py", "fixture")
        self.write("build/main.py", "fixture")
        with patch("project_paths.git_top", side_effect=ValueError("Git is unavailable.")):
            self.assertEqual(self.tool("glob", pattern="**")["files"], ["src/build/main.py"])
        for path in ("goals.json", "projects.json", "goals.json.temporary"):
            with self.assertRaisesRegex(ValueError, "application data"):
                self.tool("write_file", root=APP_DATA, mode="edit", path=path, content="canary")
        example = json.loads((APP_DATA / "goals.example.json").read_text(encoding="utf-8"))
        self.assertTrue(all(not goal["folders"] for goal in example.values()))

    def test_link_to_private_file_is_rejected(self):
        target = self.write("src/.env", "private-canary")
        try:
            (self.root / "src" / "public.txt").symlink_to(target)
        except OSError:
            self.skipTest("This Windows environment does not permit creating symlinks.")
        with self.assertRaisesRegex(ValueError, "protected"):
            self.tool("read_file", path="src/public.txt")
        self.assertEqual(self.tool("grep", pattern="private-canary")["files"], [])

    @unittest.skipUnless(os.name == "nt", "Directory junctions are Windows-specific")
    def test_windows_junction_to_protected_directory_is_rejected(self):
        target = self.write("src/.ssh/private.txt", "private-canary").parent
        junction = self.root / "src" / "public"
        result = subprocess.run(["cmd.exe", "/d", "/v:off", "/c", "mklink", "/j", str(junction), str(target)],
                                capture_output=True, timeout=10)
        if result.returncode:
            self.skipTest("This Windows environment does not permit creating junctions.")
        self.assertTrue(junction.is_junction())
        with self.assertRaisesRegex(ValueError, "protected"):
            self.tool("read_file", path="src/public/private.txt")
        self.assertEqual(self.tool("glob", pattern="**/*.txt")["files"], [])

    def test_registration_duplicate_concurrency_legacy_restart_and_bad_config(self):
        registry = self.root / "goals.json"
        old = self.root / "projects.json"
        legacy = self.root / "legacy"
        first = self.root / "one" / "project"
        second = self.root / "two" / "project"
        for path in (legacy, first, second):
            path.mkdir(parents=True)
        old.write_text(json.dumps({"legacy keyword": {"pc": str(legacy)}}), encoding="utf-8")

        def app():
            return create_app(self.root / "tasks.sqlite3")

        with patch("project_registry.GOALS_FILE", registry), patch("project_registry.PROJECTS_FILE", old), patch(
            "providers._local_models", return_value=[]
        ):
            application = app()

            def register(path):
                return web_client(application).post("/api/projects", json={"path": str(path)})

            client = web_client(application)
            self.assertEqual(client.get("/api/options").json["projects"], {str(legacy): "legacy_keyword"})
            with ThreadPoolExecutor(3) as pool:
                responses = list(pool.map(register, [first, second, first]))
            self.assertEqual(sorted(response.status_code for response in responses), [200, 201, 201])
            self.assertEqual(responses[0].json, responses[2].json)
            self.assertNotEqual(responses[0].json["goal"], responses[1].json["goal"])
            self.assertEqual(set(web_client(app()).get("/api/options").json["projects"]),
                             {str(path) for path in (legacy, first, second)})
            self.assertTrue(old.exists())
            goals = json.loads(registry.read_text(encoding="utf-8"))
            goals["legacy_keyword"]["custom_metadata"] = {"owner": "fixture"}
            registry.write_text(json.dumps(goals), encoding="utf-8")
            third = self.root / "third"
            third.mkdir()
            self.assertEqual(register(third).status_code, 201)
            self.assertEqual(json.loads(registry.read_text(encoding="utf-8"))["legacy_keyword"],
                             goals["legacy_keyword"])
            for path in (self.root / "missing", Path(self.root.anchor), APP_DATA / "memory", registry):
                self.assertEqual(register(path).status_code, 400)
            self.assertEqual(client.post("/api/projects", json={"path": str(third)},
                                         headers={"Origin": "https://example.invalid"}).status_code, 403)

            before = registry.read_bytes()
            fourth = self.root / "fourth"
            fourth.mkdir()
            with patch("project_registry.os.replace", side_effect=PermissionError):
                self.assertEqual(register(fourth).status_code, 500)
            self.assertEqual(registry.read_bytes(), before)
            self.assertEqual(list(self.root.glob("goals.json.*")), [registry.with_suffix(".json.lock")])

            for malformed in (b"{broken", b'{"broken":{"folders":42}}'):
                registry.write_bytes(malformed)
                self.assertEqual(register(first).status_code, 400)
                self.assertEqual(registry.read_bytes(), malformed)

    def test_sync_self_heals_empty_chroma_and_filters_secrets_before_upsert(self):
        class FakeCollection:
            def __init__(self):
                self.rows = {}
                self.upserts = []

            def get(self, where=None, include=()):
                filters = dict(next(iter(item.items())) for item in (where or {}).get("$and", []))
                ids, metas, docs = [], [], []
                for identifier, (doc, meta) in self.rows.items():
                    if all(meta.get(key) == value for key, value in filters.items()):
                        ids.append(identifier)
                        metas.append(meta)
                        docs.append(doc)
                return {"ids": ids, "metadatas": metas, "documents": docs}

            def upsert(self, documents, metadatas, ids):
                self.upserts.append((documents, metadatas, ids))
                for identifier, doc, meta in zip(ids, documents, metadatas, strict=True):
                    self.rows[identifier] = (doc, meta)

            def delete(self, ids):
                for identifier in ids:
                    self.rows.pop(identifier, None)

        ok = self.write("ok.py", "def greet():\n    return 'hello'\n")
        secret = self.write("secret.py", 'API_KEY = "dummy-value"\n')
        col = FakeCollection()
        cache_dir = self.enterContext(tempfile.TemporaryDirectory())
        cache_file = Path(cache_dir) / "project_index_v3.json"
        folders = {str(self.root): "demo"}

        with patch("context._get_project_col", return_value=col), \
             patch("context.INDEX_CACHE_FILE", cache_file):
            self.assertTrue(sync_all_goals(folders))
            self.assertEqual(len(col.rows), 1)
            self.assertIn("greet", next(iter(col.rows.values()))[0])
            self.assertFalse(any("dummy-value" in doc for doc, _ in col.rows.values()))
            cached = json.loads(cache_file.read_text(encoding="utf-8"))
            self.assertEqual(cached[json.dumps([str(self.root), str(ok)])][4], 1)
            self.assertEqual(cached[json.dumps([str(self.root), str(secret)])][4], 0)

            col.upserts.clear()
            self.assertTrue(sync_all_goals(folders))
            self.assertEqual(col.upserts, [])

            col.rows.clear()
            self.assertTrue(sync_all_goals(folders))
            self.assertEqual(len(col.upserts), 1)
            self.assertEqual(len(col.rows), 1)

            self.write("ok.py", 'SECRET = "dummy-replaced"\n')
            self.assertEqual(index_single_file(ok, str(self.root), "demo"), 0)
            self.assertEqual(col.rows, {})
